"""Posting to X, LinkedIn and Threads with the server's own developer apps. A stand-in for all three runs on this
machine, so nothing is sent anywhere. Checks each one's sign-in (X's PKCE proof included), the upload in pieces,
waiting while the network processes the video, the post and its link, renewing sign-ins, and the plain messages
when something can't work (LinkedIn's 60 days are up, Threads can't reach a computer at home)."""
import base64, hashlib, json, os, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

seen = []
state = {"x_proc": 0, "li_status": "PROCESSING", "th_status": "IN_PROGRESS", "x_challenge": ""}


class Stand(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, headers=None):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        form = {k: v[0] for k, v in parse_qs(body.decode("latin-1")).items()} if b"=" in body and b"{" not in body[:1] else {}
        seen.append((self.command, u.path, q, dict(self.headers), body, form))
        pth = u.path
        # ---- X
        if pth == "/x/2/oauth2/token":
            want = "Basic " + base64.b64encode(b"x-client:x-secret").decode()
            if self.headers.get("Authorization") != want:
                return self._send(401, {"error": "unauthorized_client"})
            if form.get("grant_type") == "authorization_code":
                proof = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
                if proof != state["x_challenge"]:
                    return self._send(400, {"error": "invalid_request", "error_description": "code_verifier mismatch"})
                return self._send(200, {"access_token": "xa1", "refresh_token": "xr1", "expires_in": 7200,
                                        "scope": "tweet.read tweet.write users.read media offline.access"})
            return self._send(200, {"access_token": "xa2", "refresh_token": "xr2", "expires_in": 7200})
        if pth == "/x/2/users/me":
            return self._send(200, {"data": {"id": "42", "username": "clipper", "name": "Clipper"}})
        if pth == "/x/2/media/upload/initialize":
            return self._send(200, {"data": {"id": "m77", "media_key": "13_m77"}})
        if pth == "/x/2/media/upload/m77/append":
            return self._send(200, {"data": {"expires_at": 1}})
        if pth == "/x/2/media/upload/m77/finalize":
            return self._send(200, {"data": {"id": "m77", "processing_info": {"state": "pending", "check_after_secs": 1}}})
        if pth == "/x/2/media/upload":
            state["x_proc"] += 1
            st = "succeeded" if state["x_proc"] >= 2 else "in_progress"
            return self._send(200, {"data": {"id": "m77", "processing_info": {"state": st, "check_after_secs": 1}}})
        if pth == "/x/2/tweets":
            return self._send(201, {"data": {"id": "1999", "text": "t"}})
        # ---- LinkedIn
        if pth == "/li-auth/accessToken":
            return self._send(200, {"access_token": "la1", "expires_in": 5184000, "scope": "openid,profile,w_member_social"})
        if pth == "/li/v2/userinfo":
            return self._send(200, {"sub": "abc123", "name": "Sam Lee"})
        if pth == "/li/rest/videos" and q.get("action") == "initializeUpload":
            host = self.headers.get("Host")
            size = json.loads(body)["initializeUploadRequest"]["fileSizeBytes"]
            half = size // 2
            return self._send(200, {"value": {"video": "urn:li:video:V1", "uploadToken": "tok", "uploadInstructions": [
                {"uploadUrl": f"http://{host}/li-up/1", "firstByte": 0, "lastByte": half - 1},
                {"uploadUrl": f"http://{host}/li-up/2", "firstByte": half, "lastByte": size - 1}]}})
        if pth.startswith("/li-up/"):
            return self._send(200, {}, {"etag": "etag-" + pth[-1] + f"-{len(body)}"})
        if pth == "/li/rest/videos" and q.get("action") == "finalizeUpload":
            return self._send(200, {})
        if pth == "/li/rest/videos/urn%3Ali%3Avideo%3AV1" or pth == "/li/rest/videos/urn:li:video:V1":
            s0 = state["li_status"]
            state["li_status"] = "AVAILABLE"
            return self._send(200, {"status": s0})
        if pth == "/li/rest/posts":
            return self._send(201, {}, {"x-restli-id": "urn:li:share:555"})
        # ---- Threads
        if pth == "/th/oauth/access_token":
            return self._send(200, {"access_token": "short", "user_id": 17841405793187218})
        if pth == "/th/access_token":
            return self._send(200, {"access_token": "long1", "expires_in": 5183944})
        if pth == "/th/refresh_access_token":
            return self._send(200, {"access_token": "long2", "expires_in": 5183944})
        if pth == "/th/v1.0/17841405793187218" and self.command == "GET":
            return self._send(200, {"id": "17841405793187218", "username": "clips.here"})
        if pth == "/th/v1.0/17841405793187218/threads":
            return self._send(200, {"id": "C9"})
        if pth == "/th/v1.0/C9":
            s0 = state["th_status"]
            state["th_status"] = "FINISHED"
            return self._send(200, {"status": s0, "id": "C9"})
        if pth == "/th/v1.0/17841405793187218/threads_publish":
            return self._send(200, {"id": "P5"})
        if pth == "/th/v1.0/P5":
            return self._send(200, {"permalink": "https://www.threads.com/@clips.here/post/P5"})
        return self._send(404, {"error": "not here: " + pth})

    do_GET = do_POST = do_PUT = _handle


srv = ThreadingHTTPServer(("127.0.0.1", 0), Stand)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_port}"

os.environ.update(CLIPVAULT_STUDIO_DATA=tempfile.mkdtemp(prefix="pc-networks-"), DATABASE_URL="",
                  CLIPVAULT_STUDIO_X_CLIENT_ID="x-client", CLIPVAULT_STUDIO_X_CLIENT_SECRET="x-secret",
                  CLIPVAULT_STUDIO_LINKEDIN_CLIENT_ID="li-client", CLIPVAULT_STUDIO_LINKEDIN_CLIENT_SECRET="li-secret",
                  CLIPVAULT_STUDIO_THREADS_APP_ID="1234567", CLIPVAULT_STUDIO_THREADS_APP_SECRET="th-secret")
sys.path.insert(0, ".")
from studio import accounts, auth, config, ctx, db, posting   # noqa: E402
db.init()
accounts.XAPI, accounts.LI_AUTH, accounts.LI_API, accounts.TH = BASE + "/x/2", BASE + "/li-auth", BASE + "/li", BASE + "/th"
accounts.X_CHUNK = 1000                     # a small chunk, so the 2,500-byte test clip goes up in three pieces
accounts.time.sleep = lambda s: None        # no real waiting while the stand-in "processes"
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


def last(path):
    return [s for s in seen if s[1] == path][-1]


clip = Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "clip.mp4"
clip.write_bytes(os.urandom(2500))
u, _ = auth._create("networks@example.com", "N", password_hash="x")
with ctx.as_user(u.id):
    for pf in ("twitter", "linkedin", "threads"):
        check(f"{accounts.PLATFORM_NAMES[pf]} can be connected once its app is set", accounts.can_connect(pf))
    pub = accounts.apps_public()
    check("the setup panel lists the three new apps, without their secrets",
          all(k in pub for k in ("twitter", "linkedin", "threads")) and "x-secret" not in json.dumps(pub))

    # ---------------- X
    url = accounts.connect_url("twitter")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    check("X: the sign-in goes to x.com with the PKCE proof", url.startswith("https://x.com/i/oauth2/authorize?") and q["code_challenge_method"] == "S256", url)
    check("X: it asks to post and upload, and to stay signed in", set(q["scope"].split()) >= {"tweet.write", "media", "offline.access"}, q["scope"])
    state["x_challenge"] = q["code_challenge"]
    acc = accounts.connect_finish("twitter", "code1", q["state"])
    tok_req = last("/x/2/oauth2/token")
    check("X: the code is swapped with the matching proof and the app's own key", tok_req[5].get("code_verifier") and tok_req[3].get("Authorization", "").startswith("Basic "))
    check("X: the account is added by its handle", acc["platform"] == "twitter" and acc["name"] == "@clipper" and accounts.get("x_42"))
    err = ""
    try:
        accounts.connect_finish("twitter", "code1", q["state"])
    except ValueError as e:
        err = str(e)
    check("X: the same sign-in can't be used twice", "expired" in err, err)

    n0 = len(seen)
    rid, link = accounts.x_upload(accounts.get("x_42"), clip, "Big moment\n\n" + "word " * 100)
    reqs = seen[n0:]
    appends = [r for r in reqs if r[1].endswith("/append")]
    check("X: the clip goes up in pieces, numbered from 0", len(appends) == 3 and [b"segment_index" in r[4] for r in appends] == [True] * 3)
    check("X: ClipVault Studio waits until X has processed the video", sum(1 for r in reqs if r[1] == "/x/2/media/upload") == 2)
    tweet = json.loads(last("/x/2/tweets")[4])
    check("X: the post carries the video", tweet["media"]["media_ids"] == ["m77"])
    check("X: the text fits in 280 characters", len(tweet["text"]) <= 280 and tweet["text"].startswith("Big moment"), str(len(tweet["text"])))
    check("X: the post's link is kept", rid == "1999" and link == "https://x.com/clipper/status/1999", link)
    a = accounts.get("x_42"); a["expires"] = 0; accounts._put(a)
    accounts.x_upload(accounts.get("x_42"), clip, "again")
    check("X: an ended sign-in is renewed, and the new refresh token kept",
          last("/x/2/oauth2/token")[5].get("grant_type") == "refresh_token" and accounts.get("x_42")["refresh_token"] == "xr2")

    # ---------------- LinkedIn
    url = accounts.connect_url("linkedin")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    check("LinkedIn: it asks for sign-in and permission to post", set(q["scope"].split()) == {"openid", "profile", "w_member_social"}, q["scope"])
    acc = accounts.connect_finish("linkedin", "code2", q["state"])
    check("LinkedIn: the profile is added, with the date to connect again", acc["name"] == "Sam Lee" and acc["urn"] == "urn:li:person:abc123"
          and acc["detail"].startswith("Connect again by"), str(acc))
    n0 = len(seen)
    rid, link = accounts.linkedin_upload(accounts.get("li_abc123"), clip, "Big #moment (wow) @here", "Big moment")
    reqs = seen[n0:]
    check("LinkedIn: every API call names the API version", all(r[3].get("LinkedIn-Version") == config.LINKEDIN_VERSION
                                                              for r in reqs if r[1].startswith("/li/")))
    parts = [r for r in reqs if r[1].startswith("/li-up/")]
    check("LinkedIn: the clip goes up in the pieces LinkedIn asked for, every byte once", len(parts) == 2 and sum(len(r[4]) for r in parts) == 2500)
    fin = json.loads([r for r in reqs if r[2].get("action") == "finalizeUpload"][0][4])["finalizeUploadRequest"]
    check("LinkedIn: the pieces are confirmed in order", fin["uploadedPartIds"] == ["etag-1-1250", "etag-2-1250"], str(fin))
    postb = json.loads(last("/li/rest/posts")[4])
    check("LinkedIn: the post is the video, public, on the profile", postb["content"]["media"]["id"] == "urn:li:video:V1"
          and postb["author"] == "urn:li:person:abc123" and postb["visibility"] == "PUBLIC" and postb["lifecycleState"] == "PUBLISHED")
    check("LinkedIn: #, ( ) and @ show as written", postb["commentary"] == r"Big \#moment \(wow\) \@here", postb["commentary"])
    check("LinkedIn: the post's link is kept", link == "https://www.linkedin.com/feed/update/urn:li:share:555/", link)
    a = accounts.get("li_abc123"); a["expires"] = 0; accounts._put(a)
    err = ""
    try:
        accounts.linkedin_upload(accounts.get("li_abc123"), clip, "t", "t")
    except RuntimeError as e:
        err = str(e)
    check("LinkedIn: after 60 days it says to connect again", "Connect LinkedIn again" in err, err)

    # ---------------- Threads
    url = accounts.connect_url("threads")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    check("Threads: the sign-in goes to threads.com asking to publish", url.startswith("https://threads.com/oauth/authorize?") and "threads_content_publish" in q["scope"])
    acc = accounts.connect_finish("threads", "code3#_", q["state"])
    check("Threads: the long-lived sign-in is kept, with the full user id", acc["token"] == "long1" and acc["user_id"] == "17841405793187218"
          and acc["name"] == "@clips.here", str(acc))
    check("Threads: the #_ Meta adds to the code is removed", last("/th/oauth/access_token")[5].get("code") == "code3")
    err = ""
    try:
        accounts.threads_upload(accounts.get("th_17841405793187218"), clip, "t", "job1")
    except RuntimeError as e:
        err = str(e)
    check("Threads: on a computer without a public https address, it says why", "public https address" in err, err)
    config.PUBLIC_URL = "https://clipvault-studio.example"
    a = accounts.get("th_17841405793187218"); a["token_time"] = 0; accounts._put(a)
    rid, link = accounts.threads_upload(accounts.get("th_17841405793187218"), clip, "x" * 700, "job1")
    box = last("/th/v1.0/17841405793187218/threads")[5]
    check("Threads: an old sign-in is renewed first", accounts.get("th_17841405793187218")["token"] == "long2")
    check("Threads: the video is a signed link to this server", box["media_type"] == "VIDEO" and box["video_url"].startswith("https://clipvault-studio.example/pub/"))
    check("Threads: the text fits in 500 characters", len(box["text"]) <= 500)
    check("Threads: it waits for Threads, then publishes, and keeps the link", rid == "P5" and link.endswith("/post/P5"), link)

    # ---------------- through the post queue
    job = {"id": "job1", "dir": str(clip.parent), "creator": "", "clips": [{"id": "c1", "status": "done", "file": "clip.mp4",
           "title": "Big moment", "description": "What happened", "hashtags": ["gaming"]}]}
    clips_dir = clip.parent / "clips"; clips_dir.mkdir(exist_ok=True); (clips_dir / "clip.mp4").write_bytes(clip.read_bytes())
    posting.jobs.get = lambda jid: job if jid == "job1" else None
    posting.jobs.save = lambda j: None
    posting.creators.log = lambda *a: None
    posting.alerts.notify = lambda *a, **k: None
    a = accounts.get("li_abc123"); a["expires"] = time.time() + 999; accounts._put(a)
    made = posting.enqueue(job, job["clips"][0], ["x_42", "li_abc123", "th_17841405793187218"], now=True)
    check("all three can be queued together", len(made) == 3)
    for p in made:
        posting._post(p)
    check("each is posted, with its link", all(p["status"] == "posted" and p["url"] for p in made), str([(p["platform"], p["status"], p["error"]) for p in made]))
    a = accounts.get("li_abc123"); a["expires"] = 0; accounts._put(a)
    p = posting.enqueue(job, dict(job["clips"][0], id="c2"), ["li_abc123"], now=True)
    job["clips"].append(dict(job["clips"][0], id="c2"))
    posting._post(p[0])
    check("an ended LinkedIn sign-in: the post waits to retry and says to connect again",
          p[0]["status"] == "scheduled" and "Connect LinkedIn again" in (p[0]["error"] or ""), str(p[0]))

srv.shutdown()
print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
