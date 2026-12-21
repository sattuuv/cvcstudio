"""Podcast split screen: who is on screen, shot by shot, and how to draw it.

The clip's frames are read once, small. Camera cuts divide it into
shots; inside a shot, faces are grouped by where they sit into people.
Two people get a split screen, one above the other, the person on the
left on top so they never swap places. One person fills the screen,
centred on them. Nobody -- or three or more -- means the whole frame
over a blurred fill, so nobody is ever cut off. Turning away for a
moment does not make someone "gone": a change of people inside one
shot only counts when it lasts.

All of it runs on the processor with OpenCV's face finder
(studio/facecam.py): free, no service, no AI.

A plan is {"fps", "frames", "w", "h", "segments": [...]} where each
segment is {"a", "b", "mode": "split"|"full"|"fit", "boxes": [...]}:
frame numbers a..b (b not included) at the clip's frame rate, and for
each person the part of the source frame that is shown.
"""

import subprocess

from . import config
from .facecam import YUNET

W, H = 1080, 1920
HALF = H // 2
AW = 480              # the width frames are examined at
EVERY = 5             # faces are looked for in every 5th frame (cuts in every frame)
FACE_MIN = 0.035      # a face narrower than this share of the frame is too far away to be a speaker
BG = 0.5              # a face under half the biggest one's size is someone in the background
SPEAKER = 0.05        # a face narrower than this share is far off (wide shot): not zoomed in on
SEEN = 0.3            # share of a short shot's looks a person must appear in to count
HOLD = 2.0            # seconds a face may be missed (turned head, hand) and still be there
SHORT = 1.0           # seconds: a stretch shorter than this inside a shot joins its neighbour
MIN_ASPECT = 1.2      # a vertical or square video has nothing to split
MAX_SEGMENTS = 60     # past this many stretches (a montage), the shortest join their neighbours

# Where captions sit in each layout: on the seam between the halves, or
# low in the frame.
CAP_Y = {"split": HALF, "full": 1450, "fit": 1444}


def _even(v):
    """An even number of pixels, at least 2: video sizes must be even."""
    return max(2, int(v) // 2 * 2)


# --------------------------------------------------------------------------
# Looking at the clip
# --------------------------------------------------------------------------

def _read(src, start, dur, prefilter, aw, ah, fps, nice):
    """The clip's frames, small, exactly as the render will see them --
    same seek, same filters, same frame numbers."""
    import numpy as np
    from .media import NO_WINDOW
    # The first frame is put at zero before the frame rate is fixed,
    # exactly as graph() does: a frame number here has to be the same
    # frame number there.
    cmd = [*nice, "ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}",
           "-i", str(src), "-an",
           "-vf", f"{prefilter}setpts=PTS-STARTPTS,fps={fps},scale={aw}:{ah}:flags=fast_bilinear",
           "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)
    size = aw * ah * 3
    try:
        while True:
            raw = proc.stdout.read(size)
            if len(raw) < size:
                break
            yield np.frombuffer(raw, np.uint8).reshape(ah, aw, 3)
    finally:
        proc.stdout.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def _finder(aw, ah):
    """A function giving a frame's faces as (centre x, centre y, width,
    height) in the examined frame's own pixels."""
    import cv2
    detector = cv2.FaceDetectorYN.create(str(YUNET), "", (aw, ah), 0.7, 0.3, 50)

    def faces(img):
        _, found = detector.detect(img)
        return [(float(f[0] + f[2] / 2), float(f[1] + f[3] / 2), float(f[2]), float(f[3]))
                for f in (found if found is not None else []) if f[2] >= aw * FACE_MIN]

    return faces


def cuts(diffs) -> list:
    """Frames where the camera changes: a jump from the frame before that
    is large, and far larger than the movement around it. diffs[i] is
    how much frame i differs from frame i-1 (diffs[0] is 0)."""
    out = []
    for i in range(1, len(diffs)):
        around = sorted(diffs[max(1, i - 12):i] + diffs[i + 1:i + 13])
        usual = around[len(around) // 2] if around else 0.0
        if diffs[i] > 14 and diffs[i] > 3 * usual + 6 and (not out or i - out[-1] >= 4):
            out.append(i)
    return out


# --------------------------------------------------------------------------
# Who is in a shot
# --------------------------------------------------------------------------

def _nearest_track(tracks, taken, cx, cy, aw):
    """The existing person this face most likely belongs to, by place."""
    best = None
    for k, track in enumerate(tracks):
        if k in taken:
            continue
        distance = abs(track["cx"] - cx) + 0.5 * abs(track["cy"] - cy)
        if distance < max(aw * 0.1, track["w"] * 1.2) and (best is None or distance < best[0]):
            best = (distance, k)
    return best[1] if best is not None else None


def _tracks(looks, aw):
    """The people in one shot: faces grouped by where they are.
    looks: [(frame number, faces, patches)]."""
    tracks = []
    for n, (_, faces, patches) in enumerate(looks):
        biggest = max((f[2] for f in faces), default=0)
        taken = set()
        for face, patch in sorted(zip(faces, patches), key=lambda pair: -pair[0][2]):
            cx, cy, w, h = face
            if w < biggest * BG:
                continue  # background, not one of the speakers
            k = _nearest_track(tracks, taken, cx, cy, aw)
            if k is None:
                tracks.append({"cx": cx, "cy": cy, "w": w, "seen": {}, "patches": []})
                k = len(tracks) - 1
            track = tracks[k]
            taken.add(k)
            track["seen"][n] = face
            track["patches"].append(patch)
            count = len(track["seen"])
            for key, value in (("cx", cx), ("cy", cy), ("w", w)):
                track[key] += (value - track[key]) / count
    return tracks


def _alive(track) -> bool:
    """A person moves a little all the time; a face on a poster or a
    screen in the background is the same picture in every look."""
    import numpy as np
    if len(track["patches"]) < 5:
        return True
    stack = np.stack(track["patches"]).astype(np.float32)
    return float(np.abs(stack - stack.mean(axis=0)).mean()) >= 1.2


def _runs(on, value):
    """The [start, end) stretches of ``on`` holding ``value``."""
    i, count = 0, len(on)
    while i < count:
        j = i
        while j < count and on[j] == on[i]:
            j += 1
        if on[i] == value:
            yield i, j
        i = j


def _presence(track, count, hold, short):
    """Where in the shot (look by look) this person is there: brief
    misses are filled in, brief appearances are dropped."""
    on = [n in track["seen"] for n in range(count)]
    if sum(on) < max(1, count * 0.08):
        return [False] * count
    for i, j in list(_runs(on, False)):
        if j - i < hold:
            on[i:j] = [True] * (j - i)
    for i, j in list(_runs(on, True)):
        if j - i < short and count >= short:
            on[i:j] = [False] * (j - i)
    return on


def _median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _merge_short(stretches, minimum):
    """Stretches of the same people, with any stretch shorter than
    ``minimum`` looks absorbed into its longer neighbour."""
    while len(stretches) > 1:
        i = min(range(len(stretches)), key=lambda k: stretches[k][1] - stretches[k][0])
        if stretches[i][1] - stretches[i][0] >= minimum:
            break
        neighbours = [k for k in (i - 1, i + 1) if 0 <= k < len(stretches)]
        keep = max(neighbours, key=lambda k: stretches[k][1] - stretches[k][0])
        lo, hi = sorted((i, keep))
        stretches[lo:hi + 1] = [[stretches[lo][0], stretches[hi][1], stretches[keep][2]]]
    return stretches


def _shot(looks, a, b, fps, aw):
    """One camera shot as stretches:
    [(first frame, end frame, [faces of the people there, left to right])]."""
    if not looks:
        return [(a, b, [])]
    count = len(looks)
    per_second = fps / EVERY
    tracks = _tracks(looks, aw)
    living = [t for t in tracks if _alive(t)]
    tracks = living or tracks
    if count < SHORT * per_second * 1.5:
        # A very short shot: whoever is seen in enough of it.
        on = [[len(t["seen"]) >= max(1, count * SEEN)] * count for t in tracks]
    else:
        on = [_presence(t, count, int(HOLD * per_second), int(SHORT * per_second))
              for t in tracks]
    who_when = [tuple(k for k in range(len(tracks)) if on[k][n]) for n in range(count)]
    stretches = []
    for n, who in enumerate(who_when):
        if stretches and stretches[-1][2] == who:
            stretches[-1][1] = n + 1
        else:
            stretches.append([n, n + 1, who])
    stretches = _merge_short(stretches, SHORT * per_second)

    out = []
    for i, (n0, n1, who) in enumerate(stretches):
        first = a if i == 0 else looks[n0][0]
        end = b if i == len(stretches) - 1 else looks[stretches[i + 1][0]][0]
        people = []
        for k in who:
            seen_here = [tracks[k]["seen"][n] for n in range(n0, n1) if n in tracks[k]["seen"]]
            faces = seen_here or list(tracks[k]["seen"].values())
            people.append(tuple(_median([f[j] for f in faces]) for j in range(4)))
        out.append((first, end, sorted(people)))
    return out


# --------------------------------------------------------------------------
# The part of the frame shown for each person
# --------------------------------------------------------------------------

def full_box(face, src_w, src_h):
    """The 9:16 part of the frame shown for one person: as tall as the
    video, centred on them, never past the edge."""
    cw = _even(min(src_w, src_h * W / H))
    x = _even(max(0, min(src_w - cw, face[0] - cw / 2))) if face[0] > cw / 2 else 0
    return {"x": x, "y": 0, "w": cw, "h": _even(src_h)}


def half_box(face, other, src_w, src_h):
    """The 9:8 part shown in one half: head and shoulders of one person,
    keeping the other one out."""
    cx, cy, _fw, fh = face
    aspect = W / HALF
    gap = abs(other[0] - cx)
    cw = max(fh * 3.6, src_h * 0.45) * aspect
    cw = max(min(cw, gap * 1.04), src_w * 0.25)  # no wider than the space between the faces
    cw = min(cw, src_w, src_h * aspect)
    ch = cw / aspect
    x = cx - cw / 2
    mid = (cx + other[0]) / 2  # not past the middle between the two (a little is fine)
    x = min(x, mid + cw * 0.12 - cw) if cx < other[0] else max(x, mid - cw * 0.12)
    x = max(cx - cw * 0.72, min(x, cx - cw * 0.28))  # but their own face stays well inside
    x = max(0.0, min(src_w - cw, x))
    y = max(0.0, min(src_h - ch, cy - ch * 0.52))  # a little low: room for the heading above
    return {"x": _even(x) if x >= 1 else 0, "y": _even(y) if y >= 1 else 0,
            "w": _even(cw), "h": _even(ch)}


def layout_of(people, src_w, src_h) -> tuple:
    """(mode, boxes) for the people on screen, their faces in source
    pixels, left to right."""
    speakers = [f for f in people if f[2] >= src_w * SPEAKER]
    if len(speakers) == 1:
        return "full", [full_box(speakers[0], src_w, src_h)]
    if len(speakers) == 2:
        left, right = speakers
        return "split", [half_box(left, right, src_w, src_h),
                         half_box(right, left, src_w, src_h)]
    return "fit", []


# --------------------------------------------------------------------------
# Building the plan
# --------------------------------------------------------------------------

def _same_layout(last, mode, boxes, src_w, src_h) -> bool:
    """Would switching to this layout change anything worth seeing?"""
    return (last is not None and last["mode"] == mode
            and len(last["boxes"]) == len(boxes)
            and all(abs(p["x"] - q["x"]) < src_w * 0.05
                    and abs(p["y"] - q["y"]) < src_h * 0.07
                    and abs(p["w"] - q["w"]) < src_w * 0.06
                    for p, q in zip(last["boxes"], boxes)))


def _cap_segments(segs):
    """A very choppy video stays a manageable number of stretches: the
    shortest keeps joining a neighbour, still covering every frame."""
    while len(segs) > MAX_SEGMENTS:
        i = min(range(len(segs)), key=lambda k: segs[k]["b"] - segs[k]["a"])
        if i:
            segs[i - 1]["b"] = segs[i]["b"]
        else:
            segs[1]["a"] = segs[0]["a"]
        del segs[i]
    return segs


def build(diffs, looks, src_w, src_h, aw, fps) -> dict:
    """The plan from what was seen: diffs per frame, looks
    [(frame, faces, patches)] in the small examined frames."""
    total = len(diffs)
    scale = src_w / aw
    edges = [0, *cuts(diffs), total]
    segs = []
    for a, b in zip(edges, edges[1:]):
        shot_looks = [x for x in looks if a <= x[0] < b]
        for first, end, people in _shot(shot_looks, a, b, fps, aw):
            mode, boxes = layout_of([tuple(v * scale for v in f) for f in people],
                                    src_w, src_h)
            last = segs[-1] if segs else None
            # Nothing changes, or a flash too short to follow: the
            # previous stretch simply runs on.
            if _same_layout(last, mode, boxes, src_w, src_h) or (last and end - first < fps * 0.4):
                last["b"] = end
            else:
                segs.append({"a": first, "b": end, "mode": mode, "boxes": boxes})
    return {"fps": fps, "frames": total, "w": src_w, "h": src_h,
            "segments": _cap_segments(segs)}


def plan(src, start, end, src_w, src_h, prefilter="", nice=()) -> dict:
    """Look at the clip start..end of ``src`` and plan its layout.
    ``prefilter`` is a crop applied first (the part of the video a style
    shows), src_w x src_h being the size after it. None when there is
    nothing to plan: a vertical or square video, no face finder, or no
    frames."""
    import cv2
    if src_w / max(1, src_h) < MIN_ASPECT or not YUNET.is_file() or not hasattr(cv2, "FaceDetectorYN"):
        return None
    fps = config.OUT_FPS
    aw = min(AW, _even(src_w))
    ah = _even(round(aw * src_h / src_w))
    faces = _finder(aw, ah)
    diffs, looks, prev = [], [], None
    for n, img in enumerate(_read(src, start, end - start, prefilter, aw, ah, fps, list(nice))):
        small = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (64, 36),
                           interpolation=cv2.INTER_AREA)
        diffs.append(0.0 if prev is None else float(cv2.absdiff(small, prev).mean()))
        prev = small
        jumped = diffs[-1] > 14  # perhaps a new shot: look at its very first frame too
        if n % EVERY == 0 or jumped:
            found = faces(img)
            patches = []
            for cx, cy, w, h in found:
                x0, y0 = int(max(0, cx - w / 2)), int(max(0, cy - h / 2))
                part = img[y0:int(cy + h / 2) + 1, x0:int(cx + w / 2) + 1]
                patches.append(cv2.resize(cv2.cvtColor(part, cv2.COLOR_BGR2GRAY), (24, 24)))
            looks.append((n, found, patches))
    if not diffs:
        return None
    return build(diffs, looks, src_w, src_h, aw, fps)


# --------------------------------------------------------------------------
# Drawing the plan
# --------------------------------------------------------------------------

def _crop(box) -> str:
    return f"crop={box['w']}:{box['h']}:{box['x']}:{box['y']}"


def _segment_filters(p, i, seg, last: bool) -> list:
    """The filter steps that lay out one stretch, [s{i}] in, [p{i}] out."""
    cut = (f"[s{i}]trim=start_frame={seg['a']}"
           + ("" if last else f":end_frame={seg['b']}")
           + ",setpts=PTS-STARTPTS")
    if seg["mode"] == "full":
        return [f"{cut},{_crop(seg['boxes'][0])},scale={W}:{H},setsar=1[p{i}]"]
    if seg["mode"] == "split":
        top, low = seg["boxes"]
        return [
            f"{cut},split=2[t{i}][u{i}]",
            f"[t{i}]{_crop(top)},scale={W}:{HALF},setsar=1[ta{i}]",
            f"[u{i}]{_crop(low)},scale={W}:{HALF},setsar=1[ua{i}]",
            f"[ta{i}][ua{i}]vstack,drawbox=x=0:y={HALF - 3}:w={W}:h=6:color=black:t=fill[p{i}]",
        ]
    # fit: the whole frame over a blurred, darkened fill of itself
    fg = min(H, _even(round(W * p["h"] / p["w"])))
    return [
        f"{cut},split=2[a{i}][b{i}]",
        f"[a{i}]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=6:2,"
        f"scale={W}:{H},eq=brightness=-0.14:saturation=1.15[bg{i}]",
        f"[b{i}]scale={W}:{fg}[fg{i}]",
        f"[bg{i}][fg{i}]overlay=0:(H-h)/2,setsar=1[p{i}]",
    ]


def graph(p, prefilter="") -> str:
    """The ffmpeg filter that draws a plan: from [0:v] to [v0], ready for
    the captions. Each stretch is cut out by its frame numbers, laid
    out, and the stretches joined again, so the sound stays in step.

    The first frame is put at zero before the frame rate is fixed, as in
    render._filter(): after a seek the first frame still carries the
    timestamp it had in the file, and fps would fill the gap by
    repeating it, shifting every frame number the plan was built from."""
    segs, n = p["segments"], len(p["segments"])
    head = f"[0:v]{prefilter}setpts=PTS-STARTPTS,fps={p['fps']},format=yuv420p"
    head += f",split={n}" + "".join(f"[s{i}]" for i in range(n)) if n > 1 else "[s0]"
    out = [head]
    for i, seg in enumerate(segs):
        out.extend(_segment_filters(p, i, seg, last=i == n - 1))
    if n > 1:
        out.append("".join(f"[p{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v0]")
        return ";".join(out) + ";"
    return ";".join(out).replace("[p0]", "[v0]") + ";"


def cap_places(p) -> list:
    """[(from second, to second, caption height)] for the captions,
    which move with the layout."""
    return [(s["a"] / p["fps"], s["b"] / p["fps"], CAP_Y[s["mode"]])
            for s in p["segments"]]
