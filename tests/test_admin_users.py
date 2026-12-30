"""Admin account browsing at scale: with thousands of accounts seeded, the
dashboard totals, paging, filters, search and sorting must still find the
right people. Runs in-process against a throwaway data folder."""

import os
import shutil
import sys
import tempfile
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-adm-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import admin, auth, db  # noqa: E402


class Verdicts:
    def __init__(self):
        self.missed = []

    def expect_equal(self, label, actual, expected=True):
        passed = expected(actual) if callable(expected) else actual == expected
        suffix = "" if passed else f"   got {actual!r}"
        print(("PASS " if passed else "FAIL ") + label + suffix)
        if not passed:
            self.missed.append(label)


def seed_accounts(moment):
    """2600 accounts, oldest first; one admin, one disabled, two with AI use."""
    account_rows = [
        {
            "id": f"u_{index:016d}",
            "email": f"person{index}@example.com",
            "name": f"Person {index}",
            "created_at": moment - (3000 - index) * 60,
            "is_admin": index == 5,
            "disabled": index == 9,
        }
        for index in range(2600)
    ]
    usage_rows = [
        {
            "user_id": "u_0000000000000007",
            "t": moment,
            "tokens_in": 900,
            "tokens_out": 100,
            "purpose": "Video: finding clips",
        },
        {
            "user_id": "u_0000000000002599",
            "t": moment,
            "tokens_in": 10,
            "tokens_out": 5,
            "purpose": "Video: finding clips",
        },
    ]
    with db.engine.begin() as connection:
        connection.execute(db.users.insert(), account_rows)
        connection.execute(db.usage.insert(), usage_rows)


def emails_of(listing):
    return [account["email"] for account in listing["users"]]


def main():
    db.init()
    verdicts = Verdicts()
    seed_accounts(time.time())

    summary = admin.overview()
    verdicts.expect_equal("the dashboard counts every account", summary["totals"]["users"], 2600)
    verdicts.expect_equal("...and every disabled one, however old", summary["totals"]["disabled"], 1)
    verdicts.expect_equal("the dashboard no longer sends the whole list", "users" in summary, False)

    first_page = admin.user_list()
    verdicts.expect_equal(
        "50 accounts a page, newest first",
        (len(first_page["users"]), first_page["users"][0]["email"], first_page["pages"], first_page["total"]),
        (50, "person2599@example.com", 52, 2600),
    )
    verdicts.expect_equal(
        "the last page has the very first accounts",
        admin.user_list(page=52)["users"][-1]["email"],
        "person0@example.com",
    )
    verdicts.expect_equal("a page past the end shows the last one", admin.user_list(page=999)["page"], 52)
    verdicts.expect_equal(
        "Disabled finds an old account too",
        emails_of(admin.user_list(show="disabled")),
        ["person9@example.com"],
    )
    verdicts.expect_equal(
        "search finds an account from the very start",
        emails_of(admin.user_list(q="person7@")),
        ["person7@example.com"],
    )
    verdicts.expect_equal("search by name", admin.user_list(q="Person 12")["total"], 111)
    verdicts.expect_equal("Admins", emails_of(admin.user_list(show="admins")), ["person5@example.com"])
    verdicts.expect_equal(
        "sorted by AI use, an old account first",
        [(account["email"], account["tokens"]) for account in admin.user_list(sort="tokens")["users"][:2]],
        [("person7@example.com", 1000), ("person2599@example.com", 15)],
    )
    verdicts.expect_equal(
        "a made-up sort falls back to newest",
        admin.user_list(sort="password_hash")["users"][0]["email"],
        "person2599@example.com",
    )

    # Reset links die with the password they were asked under, and with
    # the account being switched off: neither containment may leave a
    # live link that changes the password afterwards.
    actor_id = "u_0000000000000005"      # the seeded admin (person5)
    from types import SimpleNamespace
    actor = SimpleNamespace(id=actor_id)
    victim, _first = auth.signup("victim@example.com", "first-password-1")
    stale_link = auth._make_link(victim.id, "reset", 3600)
    auth.change_password(victim.id, "first-password-1", "second-password-2")
    try:
        auth.reset_password(stale_link, "attacker-password-3")
        stale_result = "accepted"
    except auth.AuthError:
        stale_result = "refused"
    verdicts.expect_equal("a reset link from before a password change is dead",
                          stale_result, "refused")

    off_link = auth._make_link(victim.id, "reset", 3600)
    admin.set_disabled(actor, victim.id, True)
    try:
        auth.reset_password(off_link, "attacker-password-3")
        off_result = "accepted"
    except auth.AuthError:
        off_result = "refused"
    verdicts.expect_equal("a reset link cannot change a disabled account",
                          off_result, "refused")
    admin.set_disabled(actor, victim.id, False)
    verdicts.expect_equal("the disabled account's password is unchanged",
                          auth.login("victim@example.com", "second-password-2").id,
                          victim.id)

    # A disabled admin can be switched back on (disabling one from here
    # stays refused).
    import sqlalchemy as sa
    with db.engine.begin() as c:
        c.execute(db.users.update().where(db.users.c.id == actor_id)
                  .values(disabled=True))
    verdicts.expect_equal("a disabled admin can be switched back on",
                          admin.set_disabled(actor, actor_id, False),
                          {"ok": True, "disabled": False})

    print("ALL PASSED" if not verdicts.missed else f"{len(verdicts.missed)} failed")
    db.engine.dispose()
    shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
    return 1 if verdicts.missed else 0


if __name__ == "__main__":
    sys.exit(main())
