"""Self-hosted defaults impose no practical caps: several recordings can run
side by side (each tied to its own creator), five videos may process at
once, and creators are not rationed. In-process, scratch data folder."""

import os
import shutil
import sys
import tempfile

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-lim-")
# Clear any inherited cap settings so the built-in defaults are what run.
for setting in (
    "CLIPVAULT_STUDIO_MAX_LIVE_PER_USER",
    "CLIPVAULT_STUDIO_MAX_JOBS_PER_USER",
    "CLIPVAULT_STUDIO_MAX_UPLOAD_MB",
    "CLIPVAULT_STUDIO_MAX_VIDEO_HOURS",
    "CLIPVAULT_STUDIO_MAX_LIVE_HOURS",
    "CLIPVAULT_STUDIO_MAX_USER_GB",
    "CLIPVAULT_STUDIO_MAX_CREATORS",
):
    os.environ.pop(setting, None)
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_MAX_LIVE="20")
sys.path.insert(0, ".")

from studio import auth, config, creators, ctx, db, live, load  # noqa: E402


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect_equal(self, label, actual, expected=True):
        passed = expected(actual) if callable(expected) else actual == expected
        suffix = "" if passed else f"   got {actual!r}"
        print(("PASS " if passed else "FAIL ") + label + suffix)
        if not passed:
            self.missed.append(label)


def main():
    db.init()
    verdicts = Verdicts()

    verdicts.expect_equal("five videos at once", config.MAX_ACTIVE_JOBS_PER_USER, 5)
    uncapped = (
        config.MAX_LIVE_PER_USER,
        config.MAX_VIDEO_HOURS,
        config.MAX_LIVE_HOURS,
        config.MAX_USER_GB,
        config.MAX_UPLOAD_MB,
        config.MAX_CREATORS,
    )
    verdicts.expect_equal(
        "no cap on recordings, video length, recording length, storage, uploads or creators",
        all(value >= 10 ** 6 for value in uncapped),
    )

    owner, _ = auth._create("owner@example.com", "Owner", password_hash="x")
    launched = []

    def fake_start(session):
        live.SESSIONS[session.job["id"]] = session
        launched.append(session)

    live.Session.start = fake_start
    load.busy = lambda: False

    with ctx.as_user(owner.id):
        roster = [
            creators.create(
                {"name": f"Streamer {index}", "channel": f"https://www.twitch.tv/streamer{index}"}
            )
            for index in range(60)
        ]
        verdicts.expect_equal("more than 50 creators can be added", len(creators.all_creators()), 60)

        first_four = roster[:4]
        recordings = [live.start_session(creator) for creator in first_four]
        verdicts.expect_equal("four streams record at once", len(live.active_mine()), 4)
        verdicts.expect_equal(
            "each recording belongs to the creator it was started for",
            [recording["creator"] for recording in recordings],
            [creator["id"] for creator in first_four],
        )
        verdicts.expect_equal(
            "...and to that creator's own channel",
            [recording["source"]["url"] for recording in recordings],
            [creator["channel"] for creator in first_four],
        )
        verdicts.expect_equal(
            "...each in its own folder",
            len({session.dir for session in launched}),
            4,
        )
        verdicts.expect_equal(
            "each creator shows only its own recording",
            [live.active_for(creator["id"]).job["id"] for creator in first_four],
            [recording["id"] for recording in recordings],
        )

        try:
            live.start_session(roster[0])
            second_attempt = "started twice"
        except ValueError as refusal:
            second_attempt = str(refusal)
        verdicts.expect_equal(
            "the same creator is not recorded twice at once",
            "already being recorded" in second_attempt,
            True,
        )

    print("ALL PASSED" if not verdicts.missed else f"{len(verdicts.missed)} failed")
    db.engine.dispose()
    shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
