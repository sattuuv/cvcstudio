"""Who may see and do what, against a throwaway server.

Usage: test_permissions.py <base url> <project root> <python exe>"""
import os
import subprocess
import sys

import httpx

BASE, ROOT, PY = sys.argv[1], sys.argv[2], sys.argv[3]
ORIGIN = {"Origin": BASE}
failures = []


def check(label, actual, expected):
    passed = actual == expected if not callable(expected) else expected(actual)
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


def new_client():
    # Only this machine is contacted, so environment proxy settings are ignored:
    # with IPv6 entries in NO_PROXY, httpx 0.28.1 raises InvalidURL while merely
    # building a client, which would end the run before any check.
    return httpx.Client(base_url=BASE, timeout=30, follow_redirects=False, trust_env=False)


def register(address, extra=None):
    """Sign up, confirm the address as the emailed link would, then sign in.

    Nobody gets in before confirming."""
    session = new_client()
    payload = {"email": address, "password": "test-pass-123",
               "name": "<img src=x onerror=alert(1)>", **(extra or {})}
    reply = session.post("/api/auth/signup", json=payload, headers=ORIGIN)
    assert reply.status_code == 200 and reply.json().get("confirm"), reply.text
    confirm_code = ("import sys, sqlalchemy as sa; from studio import auth, db; db.init(); "
                    "uid = db.engine.connect().execute(sa.select(db.users.c.id).where(db.users.c.email == sys.argv[1])).scalar(); auth.mark_verified(uid)")
    subprocess.run([PY, "-c", confirm_code, address],
                   cwd=ROOT, env=os.environ, check=True, capture_output=True)
    reply = session.post("/api/auth/login",
                         json={"email": address, "password": "test-pass-123"}, headers=ORIGIN)
    assert reply.status_code == 200, reply.text
    return session, reply.json()["user"]


def admin_cli(*args):
    return subprocess.run([PY, "-m", "studio.admin", *args],
                          cwd=ROOT, env=os.environ, capture_output=True, text=True)


anonymous = new_client()
alice, alice_user = register("alice@example.com", {"is_admin": True, "role": "admin"})
bob, bob_user = register("bob@example.com")

# Signing up never makes anyone an admin, whatever the request claims.
check("first account is a normal user", alice_user["role"], "user")
check("is_admin in signup body ignored", alice_user["is_admin"], False)
check("the app says whether the AI is set up (the test copy has a stand-in)",
      alice.get("/api/status").json()["ai"]["ready"], True)

# For everyone else the admin area simply does not exist.
for who, session in (("anon", anonymous), ("user", alice)):
    for path in ("/admin", "/admin/users", "/api/admin/overview", f"/api/admin/users/{bob_user['id']}"):
        check(f"{who} GET {path} -> 404", session.get(path).status_code, 404)
    disable = session.post(f"/api/admin/users/{bob_user['id']}/disabled",
                           json={"disabled": True}, headers=ORIGIN)
    check(f"{who} disable -> 404", disable.status_code, 404)
    speech = (session.get("/api/speech").status_code,
              session.post("/api/speech/ar", headers=ORIGIN).status_code,
              session.delete("/api/speech/ar", headers=ORIGIN).status_code)
    check(f"{who} cannot see, download or remove speech models",
          speech, (404, 404, 404) if who == "user" else (401, 401, 401))
check("anon /app -> login", anonymous.get("/app").status_code, 303)
check("anon /api/status -> 401", anonymous.get("/api/status").status_code, 401)

# Nor can a user promote themselves through settings, or post cross-site.
alice.put("/api/settings", json={"is_admin": True, "role": "admin"}, headers=ORIGIN)
check("settings cannot change role", alice.get("/api/auth/me").json()["user"]["role"], "user")
check("cross-site POST refused",
      alice.post("/api/settings", json={}, headers={"Origin": "https://evil.example"}).status_code, 403)

# One user's data is invisible to another.
reply = alice.post("/api/creators", json={"name": "Alice Secret"}, headers=ORIGIN)
check("alice creates a creator", reply.status_code, 200)
creator_id = reply.json()["id"]
check("bob sees no creators", bob.get("/api/creators").json(), [])
check("bob cannot edit alice's creator",
      bob.put(f"/api/creators/{creator_id}", json={"name": "pwned"}, headers=ORIGIN).status_code, 404)
check("bob cannot record alice's creator",
      bob.post(f"/api/creators/{creator_id}/live", json={}, headers=ORIGIN).status_code,
      lambda s: s in (403, 404))
check("bob cannot read alice's avatar", bob.get(f"/api/creators/{creator_id}/avatar").status_code, 404)
check("alice's creator unchanged", alice.get("/api/creators").json()[0]["name"], "Alice Secret")
check("bob sees no jobs", bob.get("/api/jobs").json(), [])
check("bob job lookup with path tricks -> 404", bob.get("/api/jobs/..%2F..%2Fx").status_code, 404)
check("bob media guess -> 404", bob.get("/media/20260101-000000-abcdef1234/clip01.mp4").status_code, 404)
check("bob overview empty", bob.get("/api/overview").json()["creators"], [])
check("bob notifications are his own", bob.get("/api/notifications").json()["items"], [])
check("bob's AI usage is his own and empty", bob.get("/api/usage").json()["calls_total"], 0)
check("new user gets the tour", bob.get("/api/status").json()["tour"], True)
bob.put("/api/settings", json={"tour_done": True}, headers=ORIGIN)
check("tour shows once", bob.get("/api/status").json()["tour"], False)
check("alice still gets her tour", alice.get("/api/status").json()["tour"], True)

# Promote Alice by hand on the server, as an operator would.
check("grant unknown email fails", admin_cli("grant", "nobody@example.com").returncode, 1)
check("grant alice", admin_cli("grant", "alice@example.com").returncode, 0)
check("admin page loads", alice.get("/admin").status_code, 200)
check("bob still 404", bob.get("/admin").status_code, 404)
overview_reply = alice.get("/api/admin/overview")
check("admin overview", overview_reply.status_code, 200)
overview = overview_reply.json()
check("overview counts users", overview["totals"]["users"], 2)
account_list = alice.get("/api/admin/users").json()
check("the account list has both",
      sorted(user["email"] for user in account_list["users"]),
      ["alice@example.com", "bob@example.com"])
check("a normal user cannot read the account list", bob.get("/api/admin/users").status_code, 404)
check("overview never includes password hashes",
      "password" in overview_reply.text or "scrypt" in overview_reply.text, False)
check("user detail", alice.get(f"/api/admin/users/{bob_user['id']}").json()["email"], "bob@example.com")
check("user detail of an unknown account",
      alice.get("/api/admin/users/u_0000000000000000").status_code, 404)

# Disabling an account: guarded, immediate, and logged.
disable_path = f"/api/admin/users/{bob_user['id']}/disabled"
check("disable without Origin refused",
      alice.post(disable_path, json={"disabled": True}).status_code, 403)
check("disable from another site refused",
      alice.post(disable_path, json={"disabled": True},
                 headers={"Origin": "https://evil.example"}).status_code, 403)
check("disable needs a real boolean",
      alice.post(disable_path, json={"disabled": "yes"}, headers=ORIGIN).status_code, 400)
check("admin cannot disable self",
      alice.post(f"/api/admin/users/{alice_user['id']}/disabled",
                 json={"disabled": True}, headers=ORIGIN).status_code, 400)
check("disable bob", alice.post(disable_path, json={"disabled": True}, headers=ORIGIN).status_code, 200)
check("bob is signed out at once", bob.get("/api/status").status_code, 401)
bob_login = {"email": "bob@example.com", "password": "test-pass-123"}
check("bob cannot sign back in",
      new_client().post("/api/auth/login", json=bob_login, headers=ORIGIN).status_code, 400)
check("enable bob", alice.post(disable_path, json={"disabled": False}, headers=ORIGIN).status_code, 200)
log_actions = [entry["action"] for entry in alice.get("/api/admin/overview").json()["log"]][:2]
check("disabling is in the admin log", log_actions, ["enable", "disable"])
check("bob can sign in again",
      new_client().post("/api/auth/login", json=bob_login, headers=ORIGIN).status_code, 200)
check("a wrong password is refused",
      new_client().post("/api/auth/login",
                        json={"email": "bob@example.com", "password": "not-the-password"},
                        headers=ORIGIN).status_code, 400)

# Taking the role away applies from the very next request.
check("revoke alice", admin_cli("revoke", "alice@example.com").returncode, 0)
check("old admin session -> gone", alice.get("/api/admin/overview").status_code, 404)
alice_again = new_client()
alice_again.post("/api/auth/login",
                 json={"email": "alice@example.com", "password": "test-pass-123"}, headers=ORIGIN)
check("alice signed in again is a user", alice_again.get("/admin").status_code, 404)

print("\n%d failed" % len(failures) if failures else "\nALL PASSED")
sys.exit(1 if failures else 0)
