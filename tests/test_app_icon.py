"""Desktop shortcut creation and the post-update notice.

The shortcut is written into a scratch folder rather than a real desktop,
and the update notice is exercised by faking the running version.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-app-")
os.environ.update(
    DATABASE_URL="",
    CLIPVAULT_STUDIO_ACCOUNTS="0",
    CLIPVAULT_STUDIO_PUBLIC_URL="http://127.0.0.1:8765",
    CLIPVAULT_STUDIO_UPDATE_CHECK="0",
)
sys.path.insert(0, ".")

from fastapi.testclient import TestClient  # noqa: E402

from studio import db as database  # noqa: E402
from studio import server, shortcut, updates  # noqa: E402

PORT = 8765
BASE_URL = "http://127.0.0.1:8765"


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect_equal(self, label, actual, expected=True):
        passed = actual == expected
        suffix = "" if passed else f"   got {actual!r}"
        print(("PASS " if passed else "FAIL ") + label + suffix)
        if not passed:
            self.missed.append(label)


def client_from(address):
    return TestClient(server.app, base_url=BASE_URL, client=(address, 5000))


def main():
    database.init()
    verdicts = Verdicts()

    destination = tempfile.mkdtemp(prefix="pc app icon ")
    created = shortcut.create(PORT, destination)
    verdicts.expect_equal(
        "an icon is made",
        (len(created), Path(created[0]).is_file()),
        (1, True),
    )
    launch_arguments = shortcut._arguments(PORT)
    verdicts.expect_equal(
        "the icon opens the same data folder",
        (
            "--data" in launch_arguments,
            str(Path(os.environ["CLIPVAULT_STUDIO_DATA"]).resolve()) in launch_arguments,
        ),
        (True, True),
    )
    verdicts.expect_equal("the icon picture is there", shortcut.ICON.is_file(), True)

    same_origin = {"Origin": BASE_URL}
    remote = client_from("203.0.113.9")
    verdicts.expect_equal(
        "another computer can't make icons or close ClipVault Studio",
        [
            remote.post(path, headers=same_origin).status_code in (403, 409)
            for path in ("/api/app/shortcut", "/api/app/quit")
        ],
        [True, True],
    )
    local = client_from("127.0.0.1")
    verdicts.expect_equal(
        "a website can't close ClipVault Studio",
        local.post("/api/app/quit", headers={"Origin": "https://evil.example"}).status_code,
        403,
    )

    # First-ever run: nothing to announce. Then a newer build appears.
    updates.RUNNING = "a" * 40
    updates.note_version(used_before=False)
    verdicts.expect_equal("a first install says nothing", updates.updated(), None)

    updates.RUNNING = "b" * 40
    updates.note_version(used_before=True)
    verdicts.expect_equal(
        "a new version is announced",
        (updates.updated() or {}).get("version"),
        "b" * 7,
    )
    updates.note_version(used_before=True)
    verdicts.expect_equal(
        "and stays announced after another start",
        bool(updates.updated()),
        True,
    )
    verdicts.expect_equal(
        "...and knows the version it came from, for See what's new",
        (updates.updated() or {}).get("since"),
        "a" * 7,
    )

    print("ALL PASSED" if not verdicts.missed else f"{len(verdicts.missed)} FAILED")
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
