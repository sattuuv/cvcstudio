"""Open ClipVault Studio like an app.

This is what the desktop icon runs (see shortcut.py), and
`python -m studio.launch` does the same by hand. If the server is not
already answering on this computer, it is started quietly in the
background; either way ClipVault Studio then opens in its own window --
no tabs, no address bar -- when Chrome or Edge is available, and in the
usual browser when it is not.
"""
import os

# Legacy PEAKCUT_* settings are mirrored to their CLIPVAULT_STUDIO_* names
# before anything reads a setting.
from . import envcompat as _envcompat  # noqa: F401

import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import httpx

# The icon may carry the data and models folders it was made with. They
# have to land in the environment before the settings module is read, or
# the server would start on the default folders and the person would see
# an empty ClipVault Studio with none of their videos or keys.
_FOLDER_FLAGS = (("--data", "CLIPVAULT_STUDIO_DATA"),
                 ("--models", "CLIPVAULT_STUDIO_MODELS"))
if __name__ == "__main__":
    for _flag, _name in _FOLDER_FLAGS:
        # Only when a value actually follows the flag.
        if _flag in sys.argv[1:-1]:
            os.environ[_name] = sys.argv[sys.argv.index(_flag) + 1]

from . import config  # noqa: E402

__all__ = ["main"]

# How long a cold start may take before the person is told it failed.
# The first start can download the speech model, so this is generous.
_STARTUP_WAIT = 120
_LOG_NAME = "clipvault-studio.log"


def _address(port: int) -> str:
    """Where the server lives on this computer."""
    return f"http://127.0.0.1:{port}"


def _running(port: int) -> bool:
    """Whether a ClipVault Studio server is already answering on `port`."""
    try:
        answer = httpx.get(_address(port) + "/healthz", timeout=3)
    except httpx.HTTPError:
        return False
    return answer.status_code == 200


def _python() -> str:
    """The interpreter to start the server with.

    The icon itself runs under pythonw.exe so no black window appears,
    but the server writes messages as it works and pythonw has nowhere
    to put them, so the server gets the plain python.exe when there is
    one beside it.
    """
    here = Path(sys.executable)
    plain = here.with_name("python.exe")
    if here.name.lower() == "pythonw.exe" and plain.is_file():
        return str(plain)
    return str(here)


def _start(port: int):
    """Start the server in the background, detached from this launcher.

    Its output goes to a log file in the data folder: invisible day to
    day, but exactly where the failure message points when a start goes
    wrong. Closing the launcher (or the window it opened) must not take
    the server down with it, hence the detached process on every system.
    """
    env = {**os.environ,
           "CLIPVAULT_STUDIO_PORT": str(port),
           "PYTHONIOENCODING": "utf-8"}
    # Handed to the server process, which keeps it open; not closed here.
    log = open(config.DATA_DIR / _LOG_NAME, "ab")  # noqa: SIM115
    detached = ({"creationflags": subprocess.CREATE_NO_WINDOW}
                if os.name == "nt" else {"start_new_session": True})
    subprocess.Popen(
        [_python(), "-m", "studio.server"],
        cwd=config.ROOT, env=env, stdin=subprocess.DEVNULL,
        stdout=log, stderr=log, **detached)


def _browser_candidates() -> list:
    """Chrome/Edge programs that can open an app window, best first.

    Chrome is preferred over Edge on every system, and on Windows every
    usual install folder is checked for Chrome before Edge is considered
    at all.
    """
    if os.name == "nt":
        roots = [os.environ.get(name) for name in
                 ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        installs = ("Google/Chrome/Application/chrome.exe",
                    "Microsoft/Edge/Application/msedge.exe")
        return [Path(root) / install
                for install in installs for root in roots if root]
    if sys.platform == "darwin":
        return [Path(f"/Applications/{name}.app/Contents/MacOS/{name}")
                for name in ("Google Chrome", "Microsoft Edge")]
    found = (shutil.which(name) for name in
             ("google-chrome", "chromium", "chromium-browser",
              "microsoft-edge"))
    return [Path(path) for path in found if path]


def _window(url: str):
    """Show `url` in its own app window, or in the usual browser.

    Chrome and Edge both take `--app=<url>`, which opens a window with
    no tabs or address bar -- the difference between "a website I have
    to remember" and "the ClipVault Studio app on my desktop".
    """
    program = next((path for path in _browser_candidates()
                    if path.is_file()), None)
    if program is None:
        webbrowser.open(url)
        return
    subprocess.Popen([str(program), f"--app={url}"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _say(text: str):
    """Tell the person something, in a way they will actually see.

    The icon runs without a console on Windows, so printing would go
    nowhere; a message box is the only channel that reaches them.
    """
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, "ClipVault Studio", 0x10)
    else:
        print(text)


def _wait_until_up(port: int) -> bool:
    """Wait for a just-started server to answer; False if it never does."""
    deadline = time.time() + _STARTUP_WAIT
    while not _running(port):
        if time.time() > deadline:
            return False
        time.sleep(1)
    return True


def main(argv=None):
    """Start ClipVault Studio if needed, then open its window."""
    argv = sys.argv[1:] if argv is None else argv
    port = (int(argv[argv.index("--port") + 1])
            if "--port" in argv else config.PORT)
    if not _running(port):
        _start(port)
        if not _wait_until_up(port):
            return _say(
                "ClipVault Studio didn't start. What went wrong is "
                f"written in:\n{config.DATA_DIR / _LOG_NAME}")
    _window(_address(port) + "/app")


if __name__ == "__main__":
    main()
