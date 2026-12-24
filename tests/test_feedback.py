"""The admin feedback inbox.

Messages are listed newest first, stop counting as new once an admin has
actually had them on screen, and can be removed individually or as the
whole visible list.
"""

import os
import shutil
import sys
import tempfile
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-fb-")
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_VERIFY_EMAIL="0")
sys.path.insert(0, ".")

import sqlalchemy as sa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import auth, db, feedback, server  # noqa: E402

db.init()
failures = []


def record(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + ("" if matched else f"   got {actual!r}"))
    if not matched:
        failures.append(label)


def make_person(email, make_admin=False):
    person, _ = auth._create(email, email.split("@")[0], password_hash="x")
    if make_admin:
        with db.engine.begin() as connection:
            connection.execute(
                db.users.update().where(db.users.c.id == person.id).values(is_admin=True)
            )
    return person


BASE_URL = "https://clips.example.com"
ORIGIN_HEADERS = {"Origin": BASE_URL}


def signed_in_client(person):
    client = TestClient(server.app, base_url=BASE_URL, follow_redirects=False)
    client.cookies.set(auth.COOKIE, auth.start_session(person.id))
    return client


admin_person = make_person("boss@example.com", True)
free_person = make_person("free@example.com")
payer_person = make_person("payer@example.com")
tester_person = make_person("tester@example.com")
refunded_person = make_person("refunded@example.com")
gifted_person = make_person("gifted@example.com")
# These labels carry no priority: the product has no paid tier to sort by.

submitted_from = time.time() - 1000
submission_order = [
    (payer_person, "bug", "Paid: my oldest message"),
    (free_person, "idea", "Free: an idea"),
    (tester_person, "other", "Test money"),
    (refunded_person, "bug", "Refunded"),
    (gifted_person, "bug", "Gifted"),
    (payer_person, "idea", "Paid: my newer message"),
    (free_person, "bug", "Free: the newest"),
]
message_ids = {}
for offset, (sender, kind, message) in enumerate(submission_order):
    message_ids[message] = feedback.submit(sender.id, kind, message)["id"]
    with db.engine.begin() as connection:
        connection.execute(
            db.feedback.update()
            .where(db.feedback.c.id == message_ids[message])
            .values(t=submitted_from + offset)
        )

admin_client = signed_in_client(admin_person)
ordinary_client = signed_in_client(free_person)

open_listing = admin_client.get("/api/admin/feedback?status=open").json()
record(
    "newest first",
    [item["message"] for item in open_listing["items"]],
    [
        "Free: the newest",
        "Paid: my newer message",
        "Gifted",
        "Refunded",
        "Test money",
        "Free: an idea",
        "Paid: my oldest message",
    ],
)
record("each says who sent it", open_listing["items"][0]["email"], "free@example.com")
record("every message starts as new", open_listing["counts"], {"new": 7, "seen": 0, "done": 0})

# Only messages actually shown to the admin become seen, and only once.
displayed_ids = [message_ids["Paid: my newer message"], message_ids["Free: an idea"]]
record(
    "the messages an admin has on screen stop being new",
    admin_client.post("/api/admin/feedback/seen", json={"ids": displayed_ids}, headers=ORIGIN_HEADERS).json(),
    {"seen": 2},
)
record(
    "...and are not counted twice",
    admin_client.post("/api/admin/feedback/seen", json={"ids": displayed_ids}, headers=ORIGIN_HEADERS).json(),
    {"seen": 0},
)
open_listing = admin_client.get("/api/admin/feedback?status=open").json()
record(
    "seen messages stay in the open list until they are dealt with",
    (open_listing["counts"], len(open_listing["items"])),
    ({"new": 5, "seen": 2, "done": 0}, 7),
)
admin_client.post(
    f"/api/admin/feedback/{message_ids['Free: an idea']}",
    json={"status": "done"},
    headers=ORIGIN_HEADERS,
)
record(
    "a message marked done is not marked seen again",
    admin_client.post(
        "/api/admin/feedback/seen",
        json={"ids": [message_ids["Free: an idea"]]},
        headers=ORIGIN_HEADERS,
    ).json(),
    {"seen": 0},
)
record(
    "done leaves the open list",
    (
        [item["message"] for item in admin_client.get("/api/admin/feedback?status=done").json()["items"]],
        len(admin_client.get("/api/admin/feedback?status=open").json()["items"]),
    ),
    (["Free: an idea"], 6),
)
record(
    "the whole list has them all, newest first",
    [item["message"] for item in admin_client.get("/api/admin/feedback").json()["items"]][:2],
    ["Free: the newest", "Paid: my newer message"],
)

# Removal, including a message arriving while the admin is reading.
record(
    "one message can be removed",
    admin_client.post(
        "/api/admin/feedback/remove", json={"ids": [message_ids["Gifted"]]}, headers=ORIGIN_HEADERS
    ).json(),
    {"removed": 1},
)
record(
    "...and is gone for good",
    admin_client.post(
        "/api/admin/feedback/remove", json={"ids": [message_ids["Gifted"]]}, headers=ORIGIN_HEADERS
    ).json(),
    {"removed": 0},
)
late_id = feedback.submit(payer_person.id, "bug", "Arrived while the admin was reading")["id"]
visible_ids = [item["id"] for item in open_listing["items"]]
bulk_removal = admin_client.post(
    "/api/admin/feedback/remove", json={"ids": visible_ids}, headers=ORIGIN_HEADERS
).json()
remaining_listing = admin_client.get("/api/admin/feedback").json()
record("the whole list can be emptied in one go", bulk_removal["removed"], 6)
record(
    "...but a message that arrived meanwhile is never removed unread",
    [item["id"] for item in remaining_listing["items"]],
    [late_id],
)
record("the counts follow", remaining_listing["counts"], {"new": 1, "seen": 0, "done": 0})

with db.engine.connect() as connection:
    activity_details = [
        row.detail
        for row in connection.execute(
            sa.select(db.admin_log)
            .where(db.admin_log.c.action == "feedback")
            .order_by(db.admin_log.c.id)
        )
    ]
record(
    "what was removed is in the admin's activity",
    activity_details,
    ["Removed 1 feedback message", "Removed 6 feedback messages"],
)
record(
    "ids that aren't numbers are refused",
    admin_client.post(
        "/api/admin/feedback/remove", json={"ids": ["all"]}, headers=ORIGIN_HEADERS
    ).status_code,
    400,
)
record(
    "nothing named, nothing removed",
    admin_client.post("/api/admin/feedback/remove", json={}, headers=ORIGIN_HEADERS).json(),
    {"removed": 0},
)

# Non-admins get none of these powers.
record(
    "someone who isn't an admin can't see, mark or remove feedback",
    (
        ordinary_client.get("/api/admin/feedback").status_code,
        ordinary_client.post(
            "/api/admin/feedback/seen", json={"ids": [late_id]}, headers=ORIGIN_HEADERS
        ).status_code,
        ordinary_client.post(
            "/api/admin/feedback/remove", json={"ids": [late_id]}, headers=ORIGIN_HEADERS
        ).status_code,
    ),
    (404, 404, 404),
)
record(
    "...and the message is still there",
    len(admin_client.get("/api/admin/feedback").json()["items"]),
    1,
)

print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
db.engine.dispose()
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if failures else 0)
