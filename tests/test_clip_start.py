"""A clip must open on its first real frame, not a frozen repeat.

Seeking can deliver a keyframe still stamped with its position in the
source file, sometimes a second or two early. An fps filter then pads
from zero by repeating that frame: the clip starts frozen and runs long.
These checks run the filters directly in a fresh data folder."""
import array
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, ".")
SCRATCH = Path(tempfile.mkdtemp(prefix="pc-clipstart-"))
os.environ.update(
    CLIPVAULT_STUDIO_DATA=str(SCRATCH), DATABASE_URL="", CLIPVAULT_STUDIO_ACCOUNTS="0"
)
from studio import config, render, split  # noqa: E402

failures = []
REBASE = "setpts=PTS-STARTPTS"


def verify(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def rate_before_rebase(graph):
    """Graph branches that fix the frame rate before zeroing timestamps."""
    offenders = []
    for branch in graph.split(";"):
        if f"fps={config.OUT_FPS}" in branch and REBASE not in branch:
            offenders.append(branch.strip())
    return offenders


def run_ffmpeg(arguments, **kwargs):
    return subprocess.run(["ffmpeg", *arguments], **kwargs)


# Every layout zeroes the clock before it sets a frame rate.
for layout in render.LAYOUTS:
    crop_box = [0, 0, 300, 170] if layout == "gameplay" else None
    graph = render._filter(layout, 1080, crop_box)
    verify(f"{layout} puts the first frame at the start", graph.split(",")[0], f"[0:v]{REBASE}")
    verify(f"{layout} never sets a frame rate before it", rate_before_rebase(graph), [])

# The streamer's cam, whether stacked above or cut from the picture.
cam_plan = {
    "stack": True, "bh": 560, "by": 0, "sw": 300, "sh": 300,
    "sx": 900, "sy": 40, "bw": 1080, "bx": 0, "mask": None, "border": None,
}
verify(
    "a stacked cam never sets a frame rate before starting the clock",
    rate_before_rebase(render.cam_filter(cam_plan, "gameplay", 1080)),
    [],
)
cam_plan["stack"] = False
verify(
    "a cam cut from the picture never does either",
    rate_before_rebase(render.cam_filter(cam_plan, "gameplay", 1080)),
    [],
)

# A late-arriving first frame still yields exactly the requested count.
noise_source = SCRATCH / "late.mp4"
run_ffmpeg(
    [
        "-y", "-v", "error",
        "-f", "lavfi", "-i", "nullsrc=s=320x180:r=30,noise=alls=30:allf=t",
        "-t", "5", "-c:v", "libx264", "-preset", "ultrafast",
        "-g", "150", "-pix_fmt", "yuv420p", str(noise_source),
    ],
    check=True,
)
EXPECTED_FRAMES = 3 * config.OUT_FPS


def count_frames(chain):
    raw = run_ffmpeg(
        [
            "-hide_banner", "-v", "error", "-i", str(noise_source), "-t", "3", "-an",
            "-vf", chain, "-f", "rawvideo", "-",
        ],
        capture_output=True,
    ).stdout or b""
    return len(raw) // (160 * 90)


# First frame stamped 1.833s into the file clock, as after a seek.
DELAYED = "setpts=PTS+1.833/TB"
TAIL = f"fps={config.OUT_FPS},scale=160:90,format=gray"
verify(
    "without starting the clock the frame count is wrong",
    count_frames(f"{DELAYED},{TAIL}"),
    lambda count: count != EXPECTED_FRAMES,
)
verify(
    "with it, exactly the frames three seconds hold",
    count_frames(f"{DELAYED},{REBASE},{TAIL}"),
    EXPECTED_FRAMES,
)
verify(
    "and a clip that already starts at zero is unchanged",
    count_frames(f"{REBASE},{TAIL}"),
    EXPECTED_FRAMES,
)

# The podcast split graph follows the same ordering.
split_plan = {
    "fps": config.OUT_FPS,
    "frames": 90,
    "w": 1280,
    "h": 720,
    "segments": [
        {"a": 0, "b": 45, "mode": "full", "boxes": [{"x": 0, "y": 0, "w": 1280, "h": 720}]},
        {"a": 45, "b": 90, "mode": "full", "boxes": [{"x": 0, "y": 0, "w": 1280, "h": 720}]},
    ],
}
split_graph = split.graph(split_plan)
verify("the podcast split puts the first frame at the start", split_graph.split(",")[0], f"[0:v]{REBASE}")
verify("and never sets a frame rate before it", rate_before_rebase(split_graph), [])

# Sound and picture stay in step through a real seek. A flash and beep
# share one moment in a source whose only keyframe is at the start, so
# the cut lands where no keyframe sits — the old frozen-frame case.
BEAT_AT = 3.30
beat_source = SCRATCH / "beat.mp4"
video_recipe = (
    "color=c=0x101010:s=320x180:r=30:d=6,"
    "drawbox=x=0:y=0:w=320:h=180:color=white:t=fill:"
    f"enable='eq(n,{round(BEAT_AT * 30)})'"
)
audio_recipe = (
    f"aevalsrc='if(between(t,{BEAT_AT},{BEAT_AT}+0.1),0.9*sin(2*PI*1000*t),0)':s=48000:d=6"
)
run_ffmpeg(
    [
        "-y", "-v", "error",
        "-f", "lavfi", "-i", video_recipe,
        "-f", "lavfi", "-i", audio_recipe,
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "300",
        "-keyint_min", "300", "-sc_threshold", "0", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest", str(beat_source),
    ],
    check=True,
)
beat_clip = SCRATCH / "beat-clip.mp4"
run_ffmpeg(
    [
        "-y", "-v", "error", "-ss", f"{BEAT_AT:.2f}", "-t", "1.5", "-i", str(beat_source),
        "-filter_complex", render._filter("crop", 1800),
        "-map", "[v0]", "-map", "0:a:0", "-af", render.AUDIO,
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", str(beat_clip),
    ],
    check=True,
)


def brightest_frame(raw, frame_bytes):
    count = len(raw) // frame_bytes
    averages = [
        sum(raw[i * frame_bytes:(i + 1) * frame_bytes]) / frame_bytes
        for i in range(count)
    ]
    return averages.index(max(averages)), count


def flash_timing(path):
    """(second the flash appears, total frames) for a rendered clip."""
    raw = run_ffmpeg(
        ["-v", "error", "-i", str(path), "-vf", "scale=64:36,format=gray",
         "-f", "rawvideo", "-"],
        capture_output=True,
    ).stdout or b""
    index, count = brightest_frame(raw, 64 * 36)
    return index / config.OUT_FPS, count


def beep_timing(path):
    """Second at which the beep starts inside a rendered clip."""
    wav_path = path.with_suffix(".wav")
    run_ffmpeg(
        ["-y", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "48000", str(wav_path)],
        check=True,
    )
    with wave.open(str(wav_path)) as handle:
        samples = array.array("h")
        samples.frombytes(handle.readframes(handle.getnframes()))
    return first_loud_second(samples)


def first_loud_second(samples):
    peak = max(abs(sample) for sample in samples) or 1
    return next(
        index / 48000
        for index, sample in enumerate(samples)
        if abs(sample) > peak * 0.5
    )


flash_second, clip_frames = flash_timing(beat_clip)
beep_second = beep_timing(beat_clip)
within_a_frame = lambda gap: gap <= 1.0 / config.OUT_FPS + 0.005  # noqa: E731
verify(
    "a flash and a beep at the same moment still line up after the seek",
    abs(flash_second - beep_second),
    within_a_frame,
)
verify(
    "and the clip holds exactly the frames its length asks for",
    clip_frames,
    int(1.5 * config.OUT_FPS),
)

# When both streams genuinely start late (only reachable by shifting
# them, not by seeking), audio takes the same step as video: the gap the
# old chain filled with a still picture closes on both sides at once.
DELAY_SECONDS = 1.833
# Long enough to contain the beep even while it trails the picture.
LATE_DURATION = 2.5


def delayed_pair(video_chain, audio_chain):
    """Flash and beep at moment zero, both carried 1.833s late.

    Returns (flash second, beep second, frame count) after the chains.
    """
    raw_path, pcm_path = SCRATCH / "late.raw", SCRATCH / "late.pcm"
    video_source = (
        "color=c=0x101010:s=320x180:r=30:d=4,"
        "drawbox=x=0:y=0:w=320:h=180:color=white:t=fill:enable='eq(n,0)',"
        f"setpts=PTS+{DELAY_SECONDS}/TB"
    )
    audio_source = (
        "aevalsrc='if(between(t,0,0.2),0.9*sin(2*PI*1000*t),0)':s=48000:d=4,"
        f"asetpts=PTS+{DELAY_SECONDS}/TB"
    )
    run_ffmpeg(
        [
            "-y", "-v", "error",
            "-f", "lavfi", "-i", video_source,
            "-f", "lavfi", "-i", audio_source,
            "-filter_complex", f"[0:v]{video_chain}[v];[1:a]{audio_chain}[a]",
            "-map", "[v]", "-t", f"{LATE_DURATION}", "-f", "rawvideo",
            "-pix_fmt", "gray", str(raw_path),
            "-map", "[a]", "-t", f"{LATE_DURATION}", "-f", "s16le",
            "-ar", "48000", "-ac", "1", str(pcm_path),
        ],
        check=True,
    )
    index, count = brightest_frame(raw_path.read_bytes(), 160 * 90)
    samples = array.array("h")
    samples.frombytes(pcm_path.read_bytes())
    return index / config.OUT_FPS, first_loud_second(samples), count


late_video_chain = f"{REBASE},fps={config.OUT_FPS},scale=160:90,format=gray"
verify(
    "the sound is put at the start before it is made loud",
    render.AUDIO.startswith("asetpts=PTS-STARTPTS,"),
)
late_flash, late_beep, late_frames = delayed_pair(late_video_chain, render.AUDIO)
verify(
    "with the sound taking the same step the two stay together",
    abs(late_flash - late_beep),
    within_a_frame,
)
verify(
    "and the frames are exactly the length asked for",
    late_frames,
    int(LATE_DURATION * config.OUT_FPS),
)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
