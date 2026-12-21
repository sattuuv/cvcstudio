"""Deleting things for good: one clip, a creator with everything under
it, or a whole account -- plus the zip download that gathers clips up.

Nothing here can be undone, so every caller asks the person first. Work
in progress is never pulled out from under itself: a video still being
made, or a stream still being recorded, has to finish or be stopped
first, and bulk deletes leave such work alone and count it as skipped.

Two rules keep deletion from taking more than was asked for. A clip's
own source piece is removed only when it really is that clip's piece
(inside the video's folder, named for the clip) -- never the whole
video's file. And anything that changes what a user sees calls
ctx.bump(), so their open page notices on its next poll.
"""
import shutil
import time
import zipfile
from pathlib import Path

from . import auth, config, creators, ctx, db, jobs, live, usage


class Busy(Exception):
    """Something is still being worked on; deleting it now would break it."""


def _busy(job) -> bool:
    return job["status"] in ("queued", "running", "live") or job["id"] in live.SESSIONS


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)


# ---------------------------------------------------------------- clips and videos
def delete_clip(jid: str, cid: str) -> bool:
    """Remove one clip and its files. The video and its other clips stay.
    False when the video or clip is not there (or not this user's)."""
    job = jobs.get(jid)
    if not job:
        return False
    clip = next((c for c in job["clips"] if c["id"] == cid), None)
    if not clip:
        return False
    if clip.get("status") in ("queued", "rendering"):
        raise Busy("This clip is still being made. Wait for it to finish first.")

    job["clips"] = [c for c in job["clips"] if c["id"] != cid]
    jobs.save(job)

    clips_dir = Path(job["dir"]) / "clips"
    # The clip itself, its cover, its full-length version, and the
    # Studio's own files for it (plain clip, song, pictures). Names are
    # reduced to their final component: a stored name must never be able
    # to point outside the clips folder.
    from . import clipstudio
    names = [clip.get("file"), clip.get("cover"), (clip.get("full") or {}).get("file"),
             *clipstudio.files_of(clip), f"{cid}-raw.mp4"]
    for name in names:
        if name:
            _remove(clips_dir / Path(str(name)).name)
    # The captions and notes kept beside the clip, under either stem.
    for stem in {cid, Path(str(clip.get("file") or cid)).stem}:
        for ext in ("ass", "json"):
            _remove(clips_dir / f"{stem}.{ext}")
    # The piece of video fetched or recorded just for this clip -- only
    # when it is provably this clip's piece, never the whole video.
    src = clip.get("src")
    if src:
        piece = Path(src)
        try:
            home = Path(job["dir"]).resolve()
            mine = (piece.resolve().parent in (home / "clips", home)
                    and piece.name.startswith(f"{cid}.src"))
        except OSError:
            mine = False
        if mine:
            _remove(piece)
    for leftover in clips_dir.glob(f"{cid}.src.*"):   # an older piece, from before it was fetched again
        _remove(leftover)
    ctx.bump()
    return True


VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".ts", ".flv", ".m4a", ".wav", ".part", ".ytdl")


def drop_video(jid: str) -> bool:
    """Delete a video but keep the clips made from it: the whole video
    (and a recording's stream pieces) go; the clips, their covers and
    the stretches they were cut from stay, listed under the video's name
    as before. With no clips worth keeping, the video goes entirely."""
    job = jobs.get(jid)
    if not job:
        return False
    if not [c for c in job.get("clips", []) if c.get("status") != "dropped"]:
        return jobs.delete(jid)              # nothing to keep
    home = Path(job["dir"])
    if home.is_dir():
        for entry in home.iterdir():
            if entry.is_file() and entry.suffix.lower() in VIDEO_EXT:
                _remove(entry)
    for sub in ("buffer", "pieces", "segments", "chunks"):
        shutil.rmtree(home / sub, ignore_errors=True)
    job.update(video_deleted=True, source_path="")
    jobs.save(job)
    ctx.bump()
    return True


def delete_many(job_ids: list, clip_ids: list, keep_clips: bool = False) -> dict:
    """Delete several videos and clips in one go.

    What is still being worked on is left alone and counted in
    "skipped"; duplicates in the request are acted on once; clips of a
    video deleted whole are not counted again. With keep_clips, a video
    goes but the clips made from it stay (drop_video).
    """
    out = {"videos": 0, "clips": 0, "skipped": 0}
    whole = set()
    for jid in dict.fromkeys(job_ids):
        job = jobs.get(jid)
        if not job:
            continue
        if _busy(job):
            out["skipped"] += 1
            continue
        if drop_video(jid) if keep_clips else jobs.delete(jid):
            whole.add(jid)
            out["videos"] += 1
    for jid, cid in dict.fromkeys(clip_ids):
        if jid in whole:
            continue
        try:
            out["clips"] += bool(delete_clip(jid, cid))
        except Busy:
            out["skipped"] += 1
    return out


def clip_title_name(clip: dict, fallback: str = "clip") -> str:
    """The file name a downloaded clip should have, without extension:
    its title, or its hook, made safe to save on any system. A clip with
    neither keeps `fallback` (its id), so a name is never empty."""
    text = str(clip.get("title") or clip.get("hook") or fallback)
    cleaned = "".join(ch for ch in text if ch.isalnum() or ch in " -_")[:60].strip()
    return cleaned or fallback


def zip_clips(clip_ids: list, limit_gb: float = 4.0) -> Path:
    """One .zip of finished clips, for downloading many at once.

    Clips are already compressed, so they are stored, not squeezed
    again: making the file is as fast as copying. Repeated titles get
    numbered names ("Title (2).mp4") so nothing overwrites anything.
    Raises ValueError, in plain words, when nothing asked for is ready
    or the bundle would be too large.
    """
    files, total, seen = [], 0, set()
    for jid, cid in dict.fromkeys(clip_ids):
        job = jobs.get(jid)
        clip = next((c for c in (job or {}).get("clips", [])
                     if c["id"] == cid and c.get("status") == "done"), None)
        if not clip or not clip.get("file"):
            continue
        path = Path(job["dir"]) / "clips" / Path(str(clip["file"])).name
        if not path.is_file():
            continue
        total += path.stat().st_size
        if total > limit_gb * 1e9:
            raise ValueError(f"That is more than {limit_gb:g} GB of clips. Download them in smaller groups.")
        base = clip_title_name(clip, cid)
        name, number = f"{base}.mp4", 2
        while name.lower() in seen:
            name, number = f"{base} ({number}).mp4", number + 1
        seen.add(name.lower())
        files.append((path, name))
    if not files:
        raise ValueError("None of those clips are ready to download.")

    tmp = config.user_dir(ctx.uid()) / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    for old in tmp.glob("clips-*.zip"):       # leftovers from downloads that were abandoned
        try:
            if time.time() - old.stat().st_mtime > 3600:
                _remove(old)
        except OSError:
            pass
    out = tmp / f"clips-{int(time.time() * 1000)}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as bundle:
        for path, name in files:
            bundle.write(path, name)
    return out


# ---------------------------------------------------------------- creators
def _unfile(job) -> None:
    """Move a video out of a streamer's folder into the account's own
    videos, so it outlives the streamer, and point every path stored
    inside it at the new home."""
    old = Path(job["dir"])
    new = config.user_dir(ctx.uid()) / "jobs" / job["id"]
    new.parent.mkdir(parents=True, exist_ok=True)
    if old.is_dir() and not new.exists():
        shutil.move(str(old), str(new))
    old_text, new_text = str(old), str(new)

    def moved(value):
        if isinstance(value, str) and value.startswith(old_text):
            return new_text + value[len(old_text):]
        return value

    job.update(dir=new_text, creator=None, source_path=moved(job.get("source_path")))
    if isinstance(job.get("source"), dict) and job["source"].get("path"):
        job["source"]["path"] = moved(job["source"]["path"])
    for clip in job.get("clips", []):
        if clip.get("src"):
            clip["src"] = moved(clip["src"])
    jobs.save(job)


def delete_creator(cid: str, keep_videos: bool = False) -> dict:
    """Remove a streamer, their settings and folder. Their videos and
    clips go too, unless keep_videos: then they move to All videos,
    filed under no streamer."""
    if not creators.get(cid):
        return {"ok": False}
    if live.active_for(cid):
        raise Busy("This creator is being recorded. Stop the recording first.")
    mine = [j for j in jobs.list_jobs() if j.get("creator") == cid]
    if any(_busy(j) for j in mine):
        raise Busy("One of this creator's videos is still being made. Wait for it to finish first.")
    for job in mine:
        if keep_videos:
            _unfile(jobs.get(job["id"]))
        else:
            jobs.delete(job["id"])
    with creators._lock:
        creators._mine().pop(cid, None)
    shutil.rmtree(creators.root(cid), ignore_errors=True)
    ctx.bump()
    return {"ok": True, "videos": len(mine), "kept": keep_videos}


# ---------------------------------------------------------------- the whole account
def delete_account(uid: str) -> dict:
    """Remove an account and everything it owns: recordings, videos,
    clips, creators, connected accounts and history. Sign-in is removed
    too, so the same email can sign up again afterwards as a new account.

    Order matters: work in progress refuses first, while nothing has
    been touched; then the videos, then every database row that names
    the user, then the in-memory traces (sessions, creators, settings,
    scheduled posts -- which must not outlive their owner -- and usage),
    and finally the user's folder on disk.
    """
    user = auth.get_user(uid)
    if not user:
        return {"ok": False}
    if user.is_admin:
        raise Busy("Admin accounts can't be deleted. Make it a normal account first.")
    with ctx.as_user(uid):
        for session in list(live.SESSIONS.values()):
            if session.job.get("user") == uid and not session.finished:
                raise Busy("A stream is still being recorded. Stop the recording first.")
        mine = jobs.list_jobs()
        if any(_busy(j) for j in mine):
            raise Busy("A video is still being made. Wait for it to finish, then delete the account.")
        for job in mine:
            jobs.delete(job["id"])
    with db.engine.begin() as conn:
        for table in reversed(db.meta.sorted_tables):
            if table.name != "users" and "user_id" in table.c:
                conn.execute(table.delete().where(table.c.user_id == uid))
        conn.execute(db.users.delete().where(db.users.c.id == uid))
    auth.forget(uid)
    creators._mem.pop(uid, None)
    try:
        from . import accounts
        accounts._settings_mem.pop(uid, None)
    except Exception:  # noqa: BLE001 - a memory cache must not block deletion
        pass
    from . import posting
    posting.forget(uid)
    usage.forget(uid)
    shutil.rmtree(config.user_dir(uid), ignore_errors=True)
    return {"ok": True}
