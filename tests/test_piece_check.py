"""A downloaded clip stretch that turns out to be only a short stub must be
rejected instead of being cut into a clip; a complete stretch is accepted
exactly as before. Downloading and probing are stubbed out."""

import os
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-piece-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

import numpy as np  # noqa: E402

from studio import jobs, media  # noqa: E402

# What the fake probe reports as the downloaded stretch's length; the test
# flips this between the stub case and the complete case.
reported_duration = {"seconds": 2.0}


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect(self, label, condition, detail=""):
        print(("PASS " if condition else "FAIL ") + label + (f"  {detail}" if detail and not condition else ""))
        if not condition:
            self.missed.append(label)


def install_media_stubs():
    def fake_download(url, out_dir, stem, start, end, quality, exact=False):
        folder = Path(out_dir)
        folder.mkdir(parents=True, exist_ok=True)
        piece = folder / f"{stem}.mp4"
        piece.write_bytes(b"v" * 1000)
        return piece

    media.download_section = fake_download
    media.extract_audio = lambda source, wav: Path(wav).write_bytes(b"")
    media.load_audio = lambda wav: np.zeros(10, dtype=np.int16)
    media.probe = lambda path: {
        "duration": reported_duration["seconds"],
        "width": 1920,
        "height": 1080,
    }
    media.find_offset = lambda full, part, wanted, search=20.0: wanted


def fresh_job():
    """A queued clip spanning 1026.84s to 1070.0s of a long source video."""
    folder = Path(tempfile.mkdtemp())
    clip = {"id": "clip01", "start": 1026.84, "end": 1070.0, "status": "queued"}
    job = {
        "dir": str(folder),
        "options": {"quality": 1080},
        "duration": 4502.0,
        "source": {"type": "url", "url": "https://youtube.com/live/stub"},
        "clips": [clip],
    }
    return job, clip, folder


def fetch(job, clip):
    jobs._fetch_piece_once(job, clip, np.zeros(10, dtype=np.int16))


def main():
    verdicts = Verdicts()
    install_media_stubs()

    reported_duration["seconds"] = 2.0
    job, clip, folder = fresh_job()
    fetch(job, clip)
    verdicts.expect(
        "a 2-second scrap: the clip fails to fetch (and is tried again), its times untouched",
        clip["status"] == "error"
        and (clip["start"], clip["end"]) == (1026.84, 1070.0)
        and "src" not in clip,
        clip,
    )
    verdicts.expect(
        "...and the scrap is not left in the job",
        not list((folder / "clips").glob("clip01.src*")),
    )

    reported_duration["seconds"] = 80.0
    job, clip, folder = fresh_job()
    fetch(job, clip)
    verdicts.expect(
        "a whole stretch: used as before",
        clip.get("src") and clip["start"] == 1026.84 and clip["end"] == 1070.0,
        clip,
    )

    if verdicts.missed:
        print(f"\n{len(verdicts.missed)} FAILED: {verdicts.missed}")
    else:
        print("\nall passed")
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
