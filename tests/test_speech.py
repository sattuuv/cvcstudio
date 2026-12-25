"""Extra speech languages (Arabic, then Hindi) and the rules around their models.

Covers: a model is only fetched when somebody asks, a download whose
fingerprint does not match is refused and cleaned up, models in use cannot
be removed, language choices stick to videos and creators, Arabic and Hindi
words are joined and romanised correctly, Hindi's two-file CTC model is
fetched, checked and loaded as a CTC model, and a second transcription
machine is never allowed to answer Arabic or Hindi audio with the English
model. Downloads are faked.
"""
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-speech-")
os.environ.pop("CLIPVAULT_STUDIO_MODELS", None)
os.environ.update(DATABASE_URL="", CLIPVAULT_STUDIO_ACCOUNTS="0", CLIPVAULT_STUDIO_FETCH_MODEL="0",
    CLIPVAULT_STUDIO_AI_KEY="", CLIPVAULT_STUDIO_AI_KEY_FILE="",
    CLIPVAULT_STUDIO_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient
from studio import brain, config, creators, db, fetch_model, jobs, live, server, transcribe
db.init()
problems = []
BASE_URL = "http://127.0.0.1:8765"
ORIGIN_HEADER = {"Origin": BASE_URL}
client = TestClient(server.app, base_url=BASE_URL, follow_redirects=False)

def verify(label, actual, expected=True):
    matched = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if matched else "FAIL ") + label + (
        "" if matched else f"   got {ascii(actual)}"))
    if not matched:
        problems.append(label)


assert str(config.MODELS_DIR).startswith(
    os.environ["CLIPVAULT_STUDIO_DATA"]), "the test must only touch its own folder"
download_urls = []

def make_archive(name):
    staging_dir = Path(tempfile.mkdtemp(prefix="pc-tar-")) / name
    staging_dir.mkdir()
    for entry_name in ("tokens.txt", "encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx"):
        (staging_dir / entry_name).write_bytes(b'model')
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:bz2") as t:
        t.add(staging_dir, arcname=name)
    return archive_buffer.getvalue()


ARCHIVE_BYTES = {k: make_archive(model_row[1]) for k, model_row in fetch_model.MODELS.items()}
tampered_langs = set()

class DownloadAnswer(io.BytesIO):

    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

HI_MODEL_BYTES = b'hindi-model'
HI_TOKENS_BYTES = b'hindi-tokens'

def stub_open(url, timeout=None, context=None):
    download_urls.append(url)
    if url == config.ASR_MODEL_HI_TOKENS_URL:
        return DownloadAnswer(HI_TOKENS_BYTES)
    language = next((k for k, model_row in fetch_model.MODELS.items() if model_row[2] == url))
    body = HI_MODEL_BYTES if language == "hi" else ARCHIVE_BYTES[language]
    return DownloadAnswer(body + (b'changed' if language in tampered_langs else b''))


# The model catalogue: separate folders, pinned address and fingerprint.
verify("English, Arabic and Hindi are known", sorted(fetch_model.MODELS), ["ar", "en", "hi"])
verify("Hindi is a CTC model, English and Arabic are transducers",
    [fetch_model.kind(k) for k in ("en", "ar", "hi")],
    ["transducer", "transducer", "nemo_ctc"])
verify("Hindi's addresses name one fixed version of the files, not the latest",
    (fetch_model.MODELS["hi"][2], config.ASR_MODEL_HI_TOKENS_URL),
    lambda urls: all("/resolve/main/" not in u and re.search("/resolve/[0-9a-f]{40}/", u)
                     for u in urls))
verify("Hindi's fingerprints are known, so both files are checked",
    (fetch_model.MODELS["hi"][5], config.ASR_MODEL_HI_TOKENS_SHA256),
    lambda hs: all(re.fullmatch("[0-9a-f]{64}", h) for h in hs))
verify("Hindi's credit names AI4Bharat and its licence",
    fetch_model.MODELS["hi"][4], lambda c: "AI4Bharat" in c and "MIT" in c)
verify("Arabic is downloaded from its own address, not English's",
    fetch_model.MODELS["ar"][2] != fetch_model.MODELS["en"][2], True)
verify("Arabic's address names one fixed version of the file, not the latest",
    fetch_model.MODELS["ar"][2], lambda u: "/resolve/main/" not in u and
    re.search("/resolve/[0-9a-f]{40}/", u))
verify("Arabic's fingerprint is known, so the download is checked", fetch_model.MODELS["ar"][5],
    lambda h: re.fullmatch("[0-9a-f]{64}", h))
mirror_output = subprocess.run([sys.executable, "-c",
    "from studio import fetch_model as f; print(f.MODELS['ar'][2]); print(f.MODELS['ar'][5])"],
    env={**os.environ, "CLIPVAULT_STUDIO_ASR_MODEL_AR_URL": "https://mirror.example/ar.tar.bz2"},
    capture_output=True, text=True).stdout.split()
verify(
    "a mirror set with CLIPVAULT_STUDIO_ASR_MODEL_AR_URL is used, and still checked against the same fingerprint",
    mirror_output, ["https://mirror.example/ar.tar.bz2", fetch_model.MODELS["ar"][5]])
saved_ar_row = fetch_model.MODELS["ar"]
fetch_model.MODELS["ar"] = saved_ar_row[:5] + (hashlib.sha256(ARCHIVE_BYTES["ar"]).hexdigest(),) + saved_ar_row[6:]
saved_hi_row = fetch_model.MODELS["hi"]
fetch_model.MODELS["hi"] = saved_hi_row[:5] + (hashlib.sha256(HI_MODEL_BYTES).hexdigest(),) + saved_hi_row[6:]
config.ASR_MODEL_HI_TOKENS_SHA256 = hashlib.sha256(HI_TOKENS_BYTES).hexdigest()
fetch_model.urllib.request.urlopen = stub_open
verify("each language has its own folder", fetch_model.folder("ar") != fetch_model.folder("en"),
    True)
verify("nothing is here to begin with", (fetch_model.status("en"), fetch_model.status("ar")),
    ("missing", "missing"))
try:
    fetch_model.ensure("ar", start=False)
    message = ""
except RuntimeError as e:
    message = str(e)

# Nothing downloads itself: needing a missing model is an instruction,
# not a silent fetch.
verify("a video needing Arabic says what to do instead of downloading", ("Speech models" in message,
    download_urls), (True, []))
try:
    transcribe._new("ar")
    message = ""
except RuntimeError as e:
    message = str(e)
verify("...and so does loading the model for transcribing", ("Speech models" in message,
    download_urls), (True, []))
response = client.get("/api/speech").json()["models"]

# The Speech models routes: list, download, remove -- with the
# fingerprint check refusing a tampered file.
verify("the page lists every language with its size", [(model_row["lang"], model_row["state"],
    model_row["size_mb"] > 0) for model_row in response], [("en", "missing", True), ("ar",
    "missing", True), ("hi", "missing", True)])
verify("an unknown language is refused", client.post("/api/speech/xx",
    headers=ORIGIN_HEADER).status_code, 400)
verify("another website cannot start a download", client.post("/api/speech/ar",
    headers={"Origin": "https://evil.example"}).status_code, 403)
verify("...and nothing was downloaded", download_urls, [])
tampered_langs.add("ar")
try:
    fetch_model.ensure("ar")
    message = ""
except RuntimeError as e:
    message = str(e)
verify("a downloaded file with the wrong fingerprint is refused, in plain words",
    ("not the one it expects" in message and "Nothing was unpacked" in message,
    fetch_model.ready("ar")), (True, False))
verify("...it says which fingerprint it got and which it expected",
    fetch_model.MODELS["ar"][5] in message and "SHA-256" in message, True)
verify("...the reason is shown on the Speech models page",
    "not the expected one" in fetch_model.state["ar"]["error"], True)
verify("...and nothing is left behind",
    sorted((entry.name for entry in config.MODELS_DIR.iterdir())) if config.MODELS_DIR.exists(
    ) else [], [])
tampered_langs.clear()
download_urls.clear()
verify("the owner can start the Arabic download", client.post("/api/speech/ar",
    headers=ORIGIN_HEADER).status_code, 200)
for _ in range(100):
    if fetch_model.status("ar") == "ready":
        break
    time.sleep(0.05)
verify("Arabic arrives whole, in its own folder", (fetch_model.ready("ar"),
    sorted((entry.name for entry in fetch_model.folder("ar").iterdir()))), (True,
    ["decoder.int8.onnx", "encoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"]))
verify("English was not touched", fetch_model.ready("en"), False)
verify("nothing is left over from the download",
    sorted((entry.name for entry in config.MODELS_DIR.iterdir())), [fetch_model.MODELS["ar"][1]])
verify("the status tells every page Arabic is ready",
    client.get("/api/status").json()["speech"]["ar"]["state"], "ready")
verify("asking again downloads nothing more", (client.post("/api/speech/ar",
    headers=ORIGIN_HEADER).status_code, len(download_urls)), (200, 1))
verify("English can't be removed", client.delete("/api/speech/en",
    headers=ORIGIN_HEADER).status_code, 400)
transcribe._pool("ar").made += 1
verify("a model in use is not removed", (client.delete("/api/speech/ar",
    headers=ORIGIN_HEADER).status_code, fetch_model.ready("ar")), (409, True))
transcribe._pool("ar").made -= 1
verify("Arabic can be removed when nothing uses it", (client.delete("/api/speech/ar",
    headers=ORIGIN_HEADER).status_code, fetch_model.folder("ar").exists()), (200, False))

# Hindi: the same opt-in rules, but the model arrives as two plain files
# (network + word list), each fingerprint-checked, and loads as CTC.
download_urls.clear()
try:
    fetch_model.ensure("hi", start=False)
    message = ""
except RuntimeError as e:
    message = str(e)
verify("a video needing Hindi says what to do instead of downloading",
    ("Hindi" in message and "Speech models" in message, download_urls), (True, []))
tampered_langs.add("hi")
try:
    fetch_model.ensure("hi")
    message = ""
except RuntimeError as e:
    message = str(e)
verify("a Hindi file with the wrong fingerprint is refused and nothing is left behind",
    ("not the one it expects" in message, fetch_model.ready("hi"),
     sorted((entry.name for entry in config.MODELS_DIR.iterdir()))), (True, False, []))
tampered_langs.clear()
download_urls.clear()
verify("the owner can start the Hindi download", client.post("/api/speech/hi",
    headers=ORIGIN_HEADER).status_code, 200)
for _ in range(100):
    if fetch_model.status("hi") == "ready":
        break
    time.sleep(0.05)
verify("Hindi arrives whole, in its own folder, as model + word list",
    (fetch_model.ready("hi"),
     sorted((entry.name for entry in fetch_model.folder("hi").iterdir())),
     len(download_urls)),
    (True, ["model.int8.onnx", "tokens.txt"], 2))
verify("the status tells every page Hindi is ready",
    client.get("/api/status").json()["speech"]["hi"]["state"], "ready")
ctc_calls = []
class FakeRecognizer:
    @staticmethod
    def from_nemo_ctc(**kwargs):
        ctc_calls.append(kwargs)
        return "hindi-recognizer"
    @staticmethod
    def from_transducer(**kwargs):
        ctc_calls.append({"transducer": kwargs})
        return "transducer-recognizer"
saved_sherpa = transcribe._sherpa
transcribe._sherpa = lambda: type("FakeSherpa", (), {"OfflineRecognizer": FakeRecognizer})
try:
    made = transcribe._new("hi")
finally:
    transcribe._sherpa = saved_sherpa
verify("Hindi loads through the CTC loader, with its own files",
    (made, ctc_calls[0]["model"].endswith("model.int8.onnx"),
     ctc_calls[0]["tokens"].endswith("tokens.txt"), ctc_calls[0]["sample_rate"]),
    ("hindi-recognizer", True, True, 16000))
verify("Hindi can be removed when nothing uses it", (client.delete("/api/speech/hi",
    headers=ORIGIN_HEADER).status_code, fetch_model.folder("hi").exists()), (200, False))
try:
    transcribe._new("hi")
    message = ""
except RuntimeError as e:
    message = str(e)
verify("...and needing it afterwards says what to do, without downloading",
    "Speech models" in message, True)

# Language choice per video and per creator.
verify("a video can be marked as Arabic", jobs.clean_options({"lang": "ar"}), {"lang": "ar"})
verify("a video can be marked as Hindi", jobs.clean_options({"lang": "hi"}), {"lang": "hi"})
verify("an unknown language becomes English", jobs.clean_options({"lang": "xx"}), {"lang": "en"})
verify("videos are English unless chosen", jobs.DEFAULTS["lang"], "en")
verify("a creator can speak Arabic", creators._clean({"lang": "ar"}), {"lang": "ar"})
verify("a creator can speak Hindi", creators._clean({"lang": "hi"}), {"lang": "hi"})
verify("...but not a made-up language", creators._clean({"lang": "<b>"}), {"lang": "en"})
response = client.post("/api/creators", json={"name": "Arabic speaker"}, headers=ORIGIN_HEADER)
creator_id = response.json()["id"]
client.put(f'/api/creators/{creator_id}', json={"lang": "ar"}, headers=ORIGIN_HEADER)
from studio import auth, ctx
with ctx.as_user(auth.local_user().id):
    creator_row = creators.get(creator_id)
    verify("the creator's language is kept", creator_row.get("lang"), "ar")
    try:
        live.start_session(creator_row, "https://www.twitch.tv/someone")
        message = ""
    except ValueError as e:
        message = str(e)
    verify("recording an Arabic creator without the model says what to do",
        "Speech models" in message, True)
token_pieces = ["▁ال", "ك", "ت", "ا", "بُ", "▁جـ", "ميل", "،", "▁ok"]
joined_words = transcribe._words(token_pieces, [0.0, 0.1, 0.2, 0.3, 0.4, 0.6, 0.7, 0.8, 1.0], 0,
    32000)
verify(
    # Arabic word joining, live matching and Roman-letter captions.
    "Arabic pieces join into words, vowel marks and the stretching line removed, punctuation kept",
    [word["w"] for word in joined_words], ["الكتاب", "جميل،", "ok"])
verify("live word matching works in Arabic letters", (live._plain("الكتابُ"),
    live._plain("Clip-That!")), ("الكتاب", "clipthat"))
from studio import roman
verify(
    "Arabic without the AI is spelled in Roman letters the caption font can draw, hamza and commas too",
    roman.to_roman("قابلت نوران أنا، إن شاء الله؟"), lambda t: not roman.OTHER_SCRIPT.search(t) and
    "," in t and ("?" in t))
arabic_transcript = "[1] " + "مرحبا بكم في الحلقة الجديدة سبسكرايب " * 3

# The AI is warned about English words in Arabic letters, only then.
verify("an Arabic transcript gets the note", brain.ARABIC_NOTE in brain._rules(15, 60,
    arabic_transcript), True)
verify("an English one does not", brain.ARABIC_NOTE in brain._rules(15, 60,
    "[1] hello and welcome back " * 5), False)
hindi_pieces = [" नम", "स्ते", " दो", "स्तों", " आज", " हम", " हिं", "दी", " में", " बात", " कर", " रहे", " हैं"]
hindi_words = transcribe._words(hindi_pieces,
    [0.1 * i for i in range(len(hindi_pieces))], 0, 32000)
verify("Hindi pieces (space-marked) join into timed Devanagari words",
    ([word["w"] for word in hindi_words], hindi_words[0]["s"] < hindi_words[-1]["s"]),
    (["नमस्ते", "दोस्तों", "आज", "हम", "हिंदी", "में", "बात", "कर", "रहे", "हैं"], True))
verify("Hindi caption words come out in Roman letters, timings kept",
    [(word["w"], word["s"]) for word in roman.words(hindi_words)][:3],
    [("namaste", hindi_words[0]["s"]), ("doston", hindi_words[1]["s"]),
     ("aaj", hindi_words[2]["s"])])
# The whole transcribe() path (pieces -> words -> timings), with the model
# faked: this is the contract every language, Hindi included, must keep.
saved_decode_pieces, saved_take_now = transcribe.decode_pieces, transcribe._take_now
transcribe._take_now = lambda lang="en": object()
transcribe.decode_pieces = lambda pieces, rec=None, lang="en": [
    (hindi_pieces, [0.1 * i for i in range(len(hindi_pieces))]) for _ in pieces]
try:
    heard = transcribe.transcribe(
        transcribe.np.full(32000, 8000, dtype="int16"), lang="hi")
finally:
    transcribe.decode_pieces, transcribe._take_now = saved_decode_pieces, saved_take_now
verify("transcribe() returns timed Hindi words end to end",
    ([word["w"] for word in heard],
     all(word["e"] > word["s"] for word in heard)),
    ([word["w"] for word in hindi_words], True))
hindi_transcript = "[1] " + "नमस्ते दोस्तों आज हम हिंदी में बात कर रहे हैं वीडियो " * 3
verify("a Hindi transcript gets the Devanagari note",
    brain.HINDI_NOTE in brain._rules(15, 60, hindi_transcript), True)
verify("...and an English one does not get it",
    brain.HINDI_NOTE in brain._rules(15, 60, "[1] hello and welcome back " * 5), False)

class RemoteReply:

    def __init__(self, code, body):
        self.status_code, self.body = (code, body)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self.body


import httpx
saved_httpx_post = httpx.post
audio_piece = [transcribe.np.zeros(16000, dtype="float32")]
old_reply = {"pieces": [{"tokens": ["▁hi"], "timestamps": [0.0]}]}
httpx.post = lambda *a, **k: RemoteReply(200, old_reply)
try:
    transcribe._decode_remote(audio_piece, "ar")
    got = "used"
except transcribe.RemoteLacks:
    got = "refused"

# A second transcription machine must never answer in the wrong language.
verify("an older machine's English answer is not used for Arabic", got, "refused")
verify("...but still used for English", transcribe._decode_remote(audio_piece, "en"), [(["▁hi"],
    [0.0])])
httpx.post = lambda *a, **k: RemoteReply(409, {})
try:
    transcribe._decode_remote(audio_piece, "ar")
    got = "used"
except transcribe.RemoteLacks:
    got = "refused"
verify("a machine without the Arabic model says so", got, "refused")
httpx.post = lambda *a, **k: RemoteReply(200, dict(old_reply, lang="ar"))
verify("a machine with the Arabic model is used", transcribe._decode_remote(audio_piece, "ar"),
    [(["▁hi"], [0.0])])
httpx.post = lambda *a, **k: RemoteReply(200, old_reply)
try:
    transcribe._decode_remote(audio_piece, "hi")
    got = "used"
except transcribe.RemoteLacks:
    got = "refused"
verify("an older machine's English answer is not used for Hindi", got, "refused")
httpx.post = lambda *a, **k: RemoteReply(200, dict(old_reply, lang="hi"))
verify("a machine with the Hindi model is used", transcribe._decode_remote(audio_piece, "hi"),
    [(["▁hi"], [0.0])])
httpx.post = saved_httpx_post
print("ALL PASSED" if not problems else f'{len(problems)} failed')
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
sys.exit(1 if problems else 0)
