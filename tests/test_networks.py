"""Posting to X, LinkedIn and Threads through the server's own developer apps.

All three services are replaced by one local stand-in that records every
request, so sign-in (including X's PKCE proof), chunked uploads, processing
waits, post links, token renewal and the plain-language failures (LinkedIn's
sixty days expiring, Threads needing a public address) can be checked
without anything leaving this machine.
"""
import base64
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
requests_seen = []
standin_state = {"x_proc": 0, "li_status": "PROCESSING", "th_status": "IN_PROGRESS",
    "x_challenge": ""}

class StandIn(BaseHTTPRequestHandler):

    def log_message(self, *a):
        pass

    def _send(self, code, body, headers=None):
        raw_body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw_body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw_body)

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b''
        owner = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(owner.query).items()}
        form_fields = {k: v[0] for k,
            v in parse_qs(body.decode("latin-1")).items(
            )} if b'=' in body and b'{' not in body[:1] else {}
        requests_seen.append((self.command, owner.path, query, dict(self.headers), body,
            form_fields))
        path_name = owner.path
        if path_name == "/x/2/oauth2/token":
            expected_auth = "Basic " + base64.b64encode(b'x-client:x-secret').decode()
            if self.headers.get("Authorization") != expected_auth:
                return self._send(401, {"error": "unauthorized_client"})
            if form_fields.get("grant_type") == "authorization_code":
                pkce_proof = base64.urlsafe_b64encode(hashlib.sha256(form_fields.get(
                    "code_verifier", "").encode()).digest()).decode().rstrip("=")
                if pkce_proof != standin_state["x_challenge"]:
                    return self._send(400, {"error": "invalid_request",
                        "error_description": "code_verifier mismatch"})
                return self._send(200, {"access_token": "xa1", "refresh_token": "xr1",
                    "expires_in": 7200,
                    "scope": "tweet.read tweet.write users.read media offline.access"})
            return self._send(200, {"access_token": "xa2", "refresh_token": "xr2",
                "expires_in": 7200})
        if path_name == "/x/2/users/me":
            return self._send(200, {"data": {"id": "42", "username": "clipper", "name": "Clipper"}})
        if path_name == "/x/2/media/upload/initialize":
            return self._send(200, {"data": {"id": "m77", "media_key": "13_m77"}})
        if path_name == "/x/2/media/upload/m77/append":
            return self._send(200, {"data": {"expires_at": 1}})
        if path_name == "/x/2/media/upload/m77/finalize":
            return self._send(200, {"data": {"id": "m77", "processing_info": {"state": "pending",
                "check_after_secs": 1}}})
        if path_name == "/x/2/media/upload":
            standin_state["x_proc"] += 1
            processing_state = "succeeded" if standin_state["x_proc"] >= 2 else "in_progress"
            return self._send(200, {"data": {"id": "m77",
                "processing_info": {"state": processing_state, "check_after_secs": 1}}})
        if path_name == "/x/2/tweets":
            return self._send(201, {"data": {"id": "1999", "text": "t"}})
        if path_name == "/li-auth/accessToken":
            return self._send(200, {"access_token": "la1", "expires_in": 5184000,
                "scope": "openid,profile,w_member_social"})
        if path_name == "/li/v2/userinfo":
            return self._send(200, {"sub": "abc123", "name": "Sam Lee"})
        if path_name == "/li/rest/videos" and query.get("action") == "initializeUpload":
            host_header = self.headers.get("Host")
            file_size = json.loads(body)["initializeUploadRequest"]["fileSizeBytes"]
            half_size = file_size // 2
            return self._send(200, {"value": {"video": "urn:li:video:V1", "uploadToken": "tok",
                "uploadInstructions": [{"uploadUrl": f'http://{host_header}/li-up/1',
                "firstByte": 0, "lastByte": half_size - 1},
                {"uploadUrl": f'http://{host_header}/li-up/2', "firstByte": half_size,
                "lastByte": file_size - 1}]}})
        if path_name.startswith("/li-up/"):
            return self._send(200, {}, {"etag": "etag-" + path_name[-1] + f'-{len(body)}'})
        if path_name == "/li/rest/videos" and query.get("action") == "finalizeUpload":
            return self._send(200, {})
        if path_name == "/li/rest/videos/urn%3Ali%3Avideo%3AV1" or path_name == "/li/rest/videos/urn:li:video:V1":
            current_status = standin_state["li_status"]
            standin_state["li_status"] = "AVAILABLE"
            return self._send(200, {"status": current_status})
        if path_name == "/li/rest/posts":
            return self._send(201, {}, {"x-restli-id": "urn:li:share:555"})
        if path_name == "/th/oauth/access_token":
            return self._send(200, {"access_token": "short", "user_id": 17841405793187218})
        if path_name == "/th/access_token":
            return self._send(200, {"access_token": "long1", "expires_in": 5183944})
        if path_name == "/th/refresh_access_token":
            return self._send(200, {"access_token": "long2", "expires_in": 5183944})
        if path_name == "/th/v1.0/17841405793187218" and self.command == "GET":
            return self._send(200, {"id": "17841405793187218", "username": "clips.here"})
        if path_name == "/th/v1.0/17841405793187218/threads":
            return self._send(200, {"id": "C9"})
        if path_name == "/th/v1.0/C9":
            current_status = standin_state["th_status"]
            standin_state["th_status"] = "FINISHED"
            return self._send(200, {"status": current_status, "id": "C9"})
        if path_name == "/th/v1.0/17841405793187218/threads_publish":
            return self._send(200, {"id": "P5"})
        if path_name == "/th/v1.0/P5":
            return self._send(200, {"permalink": "https://www.threads.com/@clips.here/post/P5"})
        return self._send(404, {"error": "not here: " + path_name})
    do_GET = do_POST = do_PUT = _handle


server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
threading.Thread(target=server.serve_forever, daemon=True).start()
STANDIN_BASE = f'http://127.0.0.1:{server.server_port}'
os.environ.update(CLIPVAULT_STUDIO_DATA=tempfile.mkdtemp(prefix="pc-networks-"), DATABASE_URL="",
    CLIPVAULT_STUDIO_X_CLIENT_ID="x-client", CLIPVAULT_STUDIO_X_CLIENT_SECRET="x-secret",
    CLIPVAULT_STUDIO_LINKEDIN_CLIENT_ID="li-client",
    CLIPVAULT_STUDIO_LINKEDIN_CLIENT_SECRET="li-secret", CLIPVAULT_STUDIO_THREADS_APP_ID="1234567",
    CLIPVAULT_STUDIO_THREADS_APP_SECRET="th-secret")
sys.path.insert(0, ".")
from studio import accounts, auth, config, ctx, db, posting
db.init()
accounts.XAPI, accounts.LI_AUTH, accounts.LI_API, accounts.TH = (STANDIN_BASE + "/x/2",
    STANDIN_BASE + "/li-auth", STANDIN_BASE + "/li", STANDIN_BASE + "/th")
accounts.X_CHUNK = 1000
accounts.time.sleep = lambda s: None
problems = []

def verify(label, condition, detail=""):
    status = "PASS " if condition else "FAIL "
    suffix = f"  {detail}" if detail and not condition else ""
    print(status + label + suffix)
    if not condition:
        problems.append(label)


def latest_request(path):
    return [s for s in requests_seen if s[1] == path][-1]


clip_file = Path(os.environ["CLIPVAULT_STUDIO_DATA"]) / "clip.mp4"
clip_file.write_bytes(os.urandom(2500))
owner, _ = auth._create("networks@example.com", "N", password_hash="x")
with ctx.as_user(owner.id):
    for platform in ("twitter", "linkedin", "threads"):
        # All three apps are configured, and their secrets stay server-side.
        verify(f'{accounts.PLATFORM_NAMES[platform]} can be connected once its app is set',
            accounts.can_connect(platform))
    public_apps = accounts.apps_public()
    verify("the setup panel lists the three new apps, without their secrets",
        all((k in public_apps for k in ("twitter", "linkedin", "threads"))) and
        "x-secret" not in json.dumps(public_apps))
    auth_url = accounts.connect_url("twitter")
    query = {k: v[0] for k, v in parse_qs(urlparse(auth_url).query).items()}
    # X: PKCE sign-in, chunked upload, processing wait, renewal.
    verify("X: the sign-in goes to x.com with the PKCE proof",
        auth_url.startswith("https://x.com/i/oauth2/authorize?") and
        query["code_challenge_method"] == "S256", auth_url)
    verify("X: it asks to post and upload, and to stay signed in",
        set(query["scope"].split()) >= {"tweet.write", "media", "offline.access"}, query["scope"])
    standin_state["x_challenge"] = query["code_challenge"]
    account = accounts.connect_finish("twitter", "code1", query["state"])
    token_request = latest_request("/x/2/oauth2/token")
    verify("X: the code is swapped with the matching proof and the app's own key",
        token_request[5].get("code_verifier") and token_request[3].get("Authorization",
        "").startswith("Basic "))
    verify("X: the account is added by its handle", account["platform"] == "twitter" and
        account["name"] == "@clipper" and accounts.get("x_42"))
    error_text = ""
    try:
        accounts.connect_finish("twitter", "code1", query["state"])
    except ValueError as e:
        error_text = str(e)
    verify("X: the same sign-in can't be used twice", "expired" in error_text, error_text)
    mark = len(requests_seen)
    remote_id, post_link = accounts.x_upload(accounts.get("x_42"), clip_file,
        'Big moment\n\n' + "word " * 100)
    new_requests = requests_seen[mark:]
    append_calls = [request_record for request_record in new_requests if request_record[1].endswith(
        "/append")]
    verify("X: the clip goes up in pieces, numbered from 0", len(append_calls) == 3 and
        [b'segment_index' in request_record[4] for request_record in append_calls] == [True] * 3)
    verify("X: ClipVault Studio waits until X has processed the video",
        sum((
        1 for request_record in new_requests if request_record[1] == "/x/2/media/upload")) == 2)
    tweet_body = json.loads(latest_request("/x/2/tweets")[4])
    verify("X: the post carries the video", tweet_body["media"]["media_ids"] == ["m77"])
    verify("X: the text fits in 280 characters", len(tweet_body["text"]) <= 280 and
        tweet_body["text"].startswith("Big moment"), str(len(tweet_body["text"])))
    verify("X: the post's link is kept", remote_id == "1999" and
        post_link == "https://x.com/clipper/status/1999", post_link)
    a = accounts.get("x_42")
    a["expires"] = 0
    accounts._put(a)
    accounts.x_upload(accounts.get("x_42"), clip_file, "again")
    verify("X: an ended sign-in is renewed, and the new refresh token kept",
        latest_request("/x/2/oauth2/token")[5].get("grant_type") == "refresh_token" and
        accounts.get("x_42")["refresh_token"] == "xr2")
    auth_url = accounts.connect_url("linkedin")
    query = {k: v[0] for k, v in parse_qs(urlparse(auth_url).query).items()}
    # LinkedIn: versioned calls, byte-range pieces, escaping, expiry.
    verify("LinkedIn: it asks for sign-in and permission to post",
        set(query["scope"].split()) == {"openid", "profile", "w_member_social"}, query["scope"])
    account = accounts.connect_finish("linkedin", "code2", query["state"])
    verify("LinkedIn: the profile is added, with the date to connect again",
        account["name"] == "Sam Lee" and account["urn"] == "urn:li:person:abc123" and
        account["detail"].startswith("Connect again by"), str(account))
    mark = len(requests_seen)
    remote_id, post_link = accounts.linkedin_upload(accounts.get("li_abc123"), clip_file,
        "Big #moment (wow) @here", "Big moment")
    new_requests = requests_seen[mark:]
    verify("LinkedIn: every API call names the API version",
        all((request_record[3].get(
        "LinkedIn-Version") == config.LINKEDIN_VERSION for request_record in new_requests if request_record[1].startswith(
        "/li/"))))
    upload_parts = [
        request_record for request_record in new_requests if request_record[1].startswith(
        "/li-up/")]
    verify("LinkedIn: the clip goes up in the pieces LinkedIn asked for, every byte once",
        len(upload_parts) == 2 and
        sum((len(request_record[4]) for request_record in upload_parts)) == 2500)
    finalize_body = json.loads([
        request_record for request_record in new_requests if request_record[2].get(
        "action") == "finalizeUpload"][0][4])["finalizeUploadRequest"]
    verify("LinkedIn: the pieces are confirmed in order",
        finalize_body["uploadedPartIds"] == ["etag-1-1250", "etag-2-1250"], str(finalize_body))
    post_body = json.loads(latest_request("/li/rest/posts")[4])
    verify("LinkedIn: the post is the video, public, on the profile",
        post_body["content"]["media"]["id"] == "urn:li:video:V1" and
        post_body["author"] == "urn:li:person:abc123" and (post_body["visibility"] == "PUBLIC") and
        (post_body["lifecycleState"] == "PUBLISHED"))
    verify("LinkedIn: #, ( ) and @ show as written",
        post_body["commentary"] == "Big \\#moment \\(wow\\) \\@here", post_body["commentary"])
    verify("LinkedIn: the post's link is kept",
        post_link == "https://www.linkedin.com/feed/update/urn:li:share:555/", post_link)
    a = accounts.get("li_abc123")
    a["expires"] = 0
    accounts._put(a)
    error_text = ""
    try:
        accounts.linkedin_upload(accounts.get("li_abc123"), clip_file, "t", "t")
    except RuntimeError as e:
        error_text = str(e)
    verify("LinkedIn: after 60 days it says to connect again",
        "Connect LinkedIn again" in error_text, error_text)
    auth_url = accounts.connect_url("threads")
    query = {k: v[0] for k, v in parse_qs(urlparse(auth_url).query).items()}
    # Threads: long-lived token, signed video link, publish wait.
    verify("Threads: the sign-in goes to threads.com asking to publish",
        auth_url.startswith("https://threads.com/oauth/authorize?") and
        "threads_content_publish" in query["scope"])
    account = accounts.connect_finish("threads", "code3#_", query["state"])
    verify("Threads: the long-lived sign-in is kept, with the full user id",
        account["token"] == "long1" and account["user_id"] == "17841405793187218" and
        (account["name"] == "@clips.here"), str(account))
    verify("Threads: the #_ Meta adds to the code is removed",
        latest_request("/th/oauth/access_token")[5].get("code") == "code3")
    error_text = ""
    try:
        accounts.threads_upload(accounts.get("th_17841405793187218"), clip_file, "t", "job1")
    except RuntimeError as e:
        error_text = str(e)
    verify("Threads: on a computer without a public https address, it says why",
        "public https address" in error_text, error_text)
    config.PUBLIC_URL = "https://clipvault-studio.example"
    a = accounts.get("th_17841405793187218")
    a["token_time"] = 0
    accounts._put(a)
    remote_id, post_link = accounts.threads_upload(accounts.get("th_17841405793187218"), clip_file,
        "x" * 700, "job1")
    container_form = latest_request("/th/v1.0/17841405793187218/threads")[5]
    verify("Threads: an old sign-in is renewed first",
        accounts.get("th_17841405793187218")["token"] == "long2")
    verify("Threads: the video is a signed link to this server",
        container_form["media_type"] == "VIDEO" and
        container_form["video_url"].startswith("https://clipvault-studio.example/pub/"))
    verify("Threads: the text fits in 500 characters", len(container_form["text"]) <= 500)
    verify("Threads: it waits for Threads, then publishes, and keeps the link",
        remote_id == "P5" and post_link.endswith("/post/P5"), post_link)
    job_row = {"id": "job1", "dir": str(clip_file.parent), "creator": "", "clips": [{"id": "c1",
        "status": "done", "file": "clip.mp4", "title": "Big moment", "description": "What happened",
        "hashtags": ["gaming"]}]}
    clips_folder = clip_file.parent / "clips"
    clips_folder.mkdir(exist_ok=True)
    (clips_folder / "clip.mp4").write_bytes(clip_file.read_bytes())
    posting.jobs.get = lambda jid: job_row if jid == "job1" else None
    posting.jobs.save = lambda j: None
    posting.creators.log = lambda *a: None
    posting.alerts.notify = lambda *a, **k: None
    a = accounts.get("li_abc123")
    a["expires"] = time.time() + 999
    accounts._put(a)
    queued_posts = posting.enqueue(job_row, job_row["clips"][0], ["x_42", "li_abc123",
        "th_17841405793187218"], now=True)
    # The same three accounts through the post queue.
    verify("all three can be queued together", len(queued_posts) == 3)
    for queued_post in queued_posts:
        posting._post(queued_post)
    verify("each is posted, with its link", all((queued_post["status"] == "posted" and
        queued_post["url"] for queued_post in queued_posts)), str([(queued_post["platform"],
        queued_post["status"], queued_post["error"]) for queued_post in queued_posts]))
    a = accounts.get("li_abc123")
    a["expires"] = 0
    accounts._put(a)
    queued_post = posting.enqueue(job_row, dict(job_row["clips"][0], id="c2"), ["li_abc123"],
        now=True)
    job_row["clips"].append(dict(job_row["clips"][0], id="c2"))
    posting._post(queued_post[0])
    verify("an ended LinkedIn sign-in: the post waits to retry and says to connect again",
        queued_post[0]["status"] == "scheduled" and
        "Connect LinkedIn again" in (queued_post[0]["error"] or ""), str(queued_post[0]))
server.shutdown()
print('\nALL PASS' if not problems else f'\n{len(problems)} FAILED: {problems}')
sys.exit(1 if problems else 0)
