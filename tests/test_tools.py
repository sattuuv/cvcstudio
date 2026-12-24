"""Fresh-install failures, explained plainly: ffmpeg missing ("[WinError 2]"),
the speech model not yet downloaded, and an AI model name the service does
not know. Runs against the code directly; nothing is downloaded."""
import io
import os
import shutil
import ssl
import sys
import tarfile
import tempfile
from pathlib import Path

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp(prefix="pc-tools-")
os.environ["DATABASE_URL"] = ""
os.environ.pop("CLIPVAULT_STUDIO_MODELS", None)   # this test creates/removes a model: own folder only
os.environ.update(CLIPVAULT_STUDIO_AI_PROVIDER="gemini",
                  CLIPVAULT_STUDIO_AI_MODELS="gemini-old",
                  CLIPVAULT_STUDIO_AI_KEY="test-key-123456")
sys.path.insert(0, ".")
from studio import ai, config, fetch_model, safe, tools   # noqa: E402

failures = []


def check(label, actual, expected=True):
    passed = expected(actual) if callable(expected) else actual == expected
    print(("PASS " if passed else "FAIL ") + label + ("" if passed else f"   got {actual!r}"))
    if not passed:
        failures.append(label)


# --- ffmpeg -------------------------------------------------------------
saved_path = os.environ.get("PATH", "")
suffix = ".exe" if sys.platform == "win32" else ""
hidden_dir = tempfile.mkdtemp(prefix="pc-ff-")
for program in tools.NEEDED:
    stub = Path(hidden_dir) / (program + suffix)
    stub.write_bytes(b"x")
    stub.chmod(0o755)
os.environ["PATH"] = tempfile.mkdtemp(prefix="pc-empty-")   # a PATH holding no ffmpeg
real_search_places = tools._places
tools._places = lambda: []
check("with ffmpeg nowhere, both programs are reported missing", tools.setup(), ["ffmpeg", "ffprobe"])
windows_error = FileNotFoundError(2, "The system cannot find the file specified")
check("the bare Windows error becomes what to do about it",
      "ffmpeg" in safe.friendly(windows_error) and "install" in safe.friendly(windows_error), True)
check("...also when it arrives as text",
      "ffmpeg" in safe.friendly(RuntimeError("[WinError 2] The system cannot find the file specified")), True)
check("an unrelated error is left as it is",
      safe.friendly(ValueError("That link is a playlist.")), "That link is a playlist.")
tools._places = lambda: [Path(hidden_dir)]
check("installed but not on the PATH yet: found in its folder and used from there",
      (tools.setup(), bool(shutil.which("ffmpeg"))), ([], True))
os.environ["PATH"] = saved_path
os.environ["CLIPVAULT_STUDIO_FFMPEG_DIR"] = hidden_dir
tools._places = real_search_places
check("CLIPVAULT_STUDIO_FFMPEG_DIR is looked in first", tools._places()[0], Path(hidden_dir))
tools.setup()

# --- the speech model ----------------------------------------------------
model_dir = config.ASR_MODEL_DIR
assert str(model_dir).startswith(os.environ["CLIPVAULT_STUDIO_DATA"]), "the test must only touch its own folder"
check("no model to begin with", fetch_model.ready(), False)
model_dir.mkdir(parents=True)
(model_dir / "tokens.txt").write_text("a 1")
check("half a model (a download that was cut off) does not count", fetch_model.ready(), False)


class FakeDownload:
    """What urlopen hands back: read() in pieces, then b"".

    With stall set, it times out partway, like a dead connection."""

    def __init__(self, data, stall=False):
        self.body = io.BytesIO(data)
        self.stall = stall
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, amount=-1):
        if self.stall and self.body.tell() > 0:
            raise TimeoutError("The read operation timed out")
        return self.body.read(5 if self.stall else amount)


def make_model_archive():
    staging = tempfile.mkdtemp(prefix="pc-tar-")
    source = Path(staging) / config.ASR_MODEL_NAME
    source.mkdir()
    for filename in ("tokens.txt", "encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx"):
        (source / filename).write_bytes(b"model")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:bz2") as archive:
        archive.add(source, arcname=config.ASR_MODEL_NAME)
    return buffer.getvalue()


download_seen = {}


def fake_urlopen(request, timeout=None, context=None):
    download_seen["timeout"] = timeout
    download_seen["context"] = context
    return FakeDownload(make_model_archive())


fetch_model.urllib.request.urlopen = fake_urlopen


class RecordingContext(ssl.SSLContext):
    """An SSL context that remembers which certificate files were loaded."""

    def load_verify_locations(self, cafile=None, capath=None, cadata=None):
        self.loaded = getattr(self, "loaded", []) + [cafile]
        return super().load_verify_locations(cafile=cafile, capath=capath, cadata=cadata)


real_context_factory = fetch_model.ssl.create_default_context
fetch_model.ssl.create_default_context = lambda: RecordingContext(ssl.PROTOCOL_TLS_CLIENT)
try:
    fetch_model.ensure()
finally:
    fetch_model.ssl.create_default_context = real_context_factory
check("the model is downloaded by itself and put in place whole",
      (fetch_model.ready(), sorted(path.name for path in model_dir.iterdir())),
      (True, ["decoder.int8.onnx", "encoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"]))
check("nothing is left over from the download",
      sorted(path.name for path in config.MODELS_DIR.iterdir()), [config.ASR_MODEL_NAME])
check("the download gives up on a silent connection instead of waiting forever",
      download_seen["timeout"], lambda t: t is not None and 0 < t <= 120)
import certifi   # noqa: E402

check("the download passes an SSL context with certifi's certificates loaded",
      (isinstance(download_seen["context"], ssl.SSLContext),
       certifi.where() in getattr(download_seen["context"], "loaded", [])), (True, True))
fetch_model.ssl.create_default_context = lambda: RecordingContext(ssl.PROTOCOL_TLS_CLIENT)
saved_certifi = sys.modules.get("certifi")
sys.modules["certifi"] = None
try:
    fallback_context = fetch_model._ssl_context()
finally:
    fetch_model.ssl.create_default_context = real_context_factory
    if saved_certifi is None:
        sys.modules.pop("certifi", None)
    else:
        sys.modules["certifi"] = saved_certifi
check("without certifi, the download falls back to the computer's default SSL context",
      (isinstance(fallback_context, ssl.SSLContext), getattr(fallback_context, "loaded", [])), (True, []))

shutil.rmtree(model_dir)


def no_internet(request, timeout=None, context=None):
    raise OSError("getaddrinfo failed")


fetch_model.urllib.request.urlopen = no_internet
try:
    fetch_model.ensure()
    message = ""
except RuntimeError as error:
    message = str(error)
check("no internet: said in plain words, and no half model left behind",
      ("internet" in message, fetch_model.ready(), model_dir.exists()), (True, False, False))
check("the real reason is shown too, so it can be fixed", "getaddrinfo failed" in message, True)
check("and so is how to try again by hand", "python -m studio.fetch_model" in message, True)

fetch_model.urllib.request.urlopen = (
    lambda request, timeout=None, context=None: FakeDownload(make_model_archive(), stall=True))
try:
    fetch_model.ensure()
    message = ""
except RuntimeError as error:
    message = str(error)
check("a connection that stalls partway fails cleanly, with its reason", "timed out" in message, True)
check("a stalled download leaves no partial file and frees the lock",
      (sorted(path.name for path in config.MODELS_DIR.iterdir()),
       fetch_model.state["en"]["doing"], fetch_model._locks["en"].locked()),
      ([], False, False))

# --- the AI --------------------------------------------------------------
check("an unknown model name",
      ai.explain("HTTP 404 models/gemini-old is not found for API version v1beta"),
      lambda s: "gemini-old" in s and "Find models" in s)
check("a refused key", ai.explain("HTTP 400 API key not valid. Please pass a valid API key."),
      lambda s: "refused the key" in s)
check("out of quota", ai.explain("HTTP 429 You exceeded your current quota"),
      lambda s: "limit" in s)
check("cannot be reached", ai.explain("[Errno 11001] getaddrinfo failed"),
      lambda s: "couldn't reach" in s)
check("anything else is not guessed at", ai.explain("something odd"), "")
ai.note_problem("HTTP 404 model not found")
check("the reason is kept for the dashboard, and cleared when the AI answers again",
      (bool(ai.problem["text"]), (ai.clear_problem(), ai.problem["text"])[1]), (True, ""))

print("ALL PASSED" if not failures else f"{len(failures)} failed")
shutil.rmtree(os.environ["CLIPVAULT_STUDIO_DATA"], ignore_errors=True)
shutil.rmtree(hidden_dir, ignore_errors=True)
sys.exit(1 if failures else 0)
