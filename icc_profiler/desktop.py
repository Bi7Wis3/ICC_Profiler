"""ICC Profiler as a desktop app: one window, no browser tab, no console.

    python -m icc_profiler.desktop            # app window
    python -m icc_profiler.desktop --browser  # open in the normal browser instead

The UI is still the same HTML pages, served by an engine that runs inside
this process on 127.0.0.1 at a free port picked at start. It is only
reachable from this PC, there is nothing to start or stop by hand and no
fixed port to collide with. The pages are shown in a chromeless app window
of a Chromium browser that is already on the PC (Microsoft Edge on every
Windows 10/11; Chrome, Chromium, Edge, Brave or Vivaldi on Linux), with a
private profile of its own, so it looks and behaves like a program window.
Without such a browser it falls back to the default browser.

The app stops by itself when its last window is closed: every page sends a
heartbeat and says goodbye when it closes (see static/js/desktop.js).
Starting it a second time opens another window on the running instance
instead of a second engine on the same jobs folder.

On Windows this runs under pythonw.exe (no console), so output goes to a
log file and errors are shown in a message box.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import uuid
import webbrowser
from pathlib import Path

APP_TITLE = "ICC Profiler"
TOKEN = uuid.uuid4().hex  # identifies this instance to a second start

# A page that closes says goodbye; if no page of ours is open this long
# afterwards (a navigation opens the next one within milliseconds), quit.
GOODBYE_GRACE_S = 8
# A page that vanished without a goodbye (browser killed, crash) counts as
# closed after this long. Browsers slow timers in minimized windows to about
# once a minute, so this must stay well above 60 s.
HEARTBEAT_TIMEOUT_S = 200
# The browser process we start says little: Edge hands the window to a copy
# of itself or restarts on a fresh profile, so its exit is no sign that the
# window closed. Only the pages count; this is how long to wait for the
# first one before giving up.
FIRST_PAGE_TIMEOUT_S = 120
# Preferred port. The window keeps its settings (theme) per address, so the
# same port each time keeps them; another free port is used when it's taken
# (below 32768: WSL in mirrored mode reserves the Linux ephemeral range).
PREFERRED_PORT = 18008

log = logging.getLogger("icc_profiler.desktop")


# --------------------------------------------------------------------------- places

def state_dir() -> Path:
    """Per-user folder for the log, the instance file and the window's browser profile."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    path = base / "ICC_Profiler"
    path.mkdir(parents=True, exist_ok=True)
    return path


def instance_file() -> Path:
    # One running instance per jobs folder: two USB copies may run side by side.
    from icc_profiler.paths import default_jobs_root

    key = uuid.uuid5(uuid.NAMESPACE_URL, str(default_jobs_root())).hex[:12]
    return state_dir() / f"instance-{key}.json"


# --------------------------------------------------------------------------- messages

def show_error(message: str) -> None:
    log.error(message)
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, APP_TITLE, 0x10)
            return
        except Exception:  # noqa: BLE001
            pass
    else:
        for cmd in (["zenity", "--error", "--no-wrap", f"--title={APP_TITLE}", f"--text={message}"],
                    ["kdialog", "--title", APP_TITLE, "--error", message],
                    ["notify-send", APP_TITLE, message]):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, check=False)
                break
    if sys.stderr:
        print(f"{APP_TITLE}: {message}", file=sys.stderr)


def setup_logging() -> Path:
    log_path = state_dir() / "desktop.log"
    if log_path.exists() and log_path.stat().st_size > 2_000_000:
        log_path.replace(log_path.with_suffix(".log.old"))
    stream = open(log_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives as long as the app
    # pythonw.exe has no console: sys.stdout/stderr are None and the first
    # print (uvicorn logs to stderr) would fail. Send everything to the log.
    if sys.stdout is None or os.name == "nt" and sys.executable.lower().endswith("pythonw.exe"):
        sys.stdout = stream
        sys.stderr = stream
    handlers: list[logging.Handler] = [logging.StreamHandler(stream)]
    if sys.stderr is not stream and sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers, force=True)
    return log_path


# --------------------------------------------------------------------------- page tracking

class Pages:
    """Which pages (windows/tabs) of the app are open, from their heartbeats."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}
        self._last_goodbye: float | None = None
        self.last_beat = 0.0
        self.ever_opened = threading.Event()

    def beat(self, page_id: str) -> None:
        with self._lock:
            self._seen[page_id] = self.last_beat = time.monotonic()
        self.ever_opened.set()

    def goodbye(self, page_id: str) -> None:
        with self._lock:
            self._seen.pop(page_id, None)
            self._last_goodbye = time.monotonic()

    def all_closed(self) -> bool:
        now = time.monotonic()
        with self._lock:
            for pid, t in list(self._seen.items()):
                if now - t > HEARTBEAT_TIMEOUT_S:
                    del self._seen[pid]
            if self._seen or not self.ever_opened.is_set():
                return False
            return self._last_goodbye is None or now - self._last_goodbye > GOODBYE_GRACE_S


def add_desktop_routes(app, pages: Pages) -> None:
    from fastapi.responses import JSONResponse, Response

    @app.get("/__desktop/ping", include_in_schema=False)
    def ping():
        return JSONResponse({"app": "icc_profiler", "token": TOKEN})

    @app.post("/__desktop/beat/{page_id}", include_in_schema=False)
    def beat(page_id: str):
        pages.beat(page_id[:64])
        return Response(status_code=204)

    @app.post("/__desktop/bye/{page_id}", include_in_schema=False)
    def bye(page_id: str):
        pages.goodbye(page_id[:64])
        return Response(status_code=204)


# --------------------------------------------------------------------------- app window

def _windows_browsers() -> list[str]:
    roots = [os.environ.get(v) for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    rels = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Chromium\Application\chrome.exe"]
    found = [str(Path(root) / rel) for rel in rels for root in roots if root and (Path(root) / rel).is_file()]
    try:  # installed somewhere else: the App Paths registry key knows
        import winreg

        for exe in ("msedge.exe", "chrome.exe"):
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
                    path = winreg.QueryValue(hive, key)
                except OSError:
                    continue
                if path and Path(path.strip('"')).is_file():
                    found.append(path.strip('"'))
    except ImportError:
        pass
    return found


LINUX_BROWSERS = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
                  "microsoft-edge-stable", "brave-browser", "brave", "vivaldi", "vivaldi-stable"]


def find_chromium() -> str | None:
    if os.environ.get("ICC_PROFILER_BROWSER"):
        return os.environ["ICC_PROFILER_BROWSER"]
    candidates = _windows_browsers() if os.name == "nt" else [p for b in LINUX_BROWSERS if (p := shutil.which(b))]
    return candidates[0] if candidates else None


def browser_profile_dir(browser: str) -> Path:
    # Snap-packaged browsers may only write below ~/snap/<name>.
    real = os.path.realpath(browser)
    if real.startswith("/snap/") or browser.startswith("/snap/"):
        name = Path(browser).name
        path = Path.home() / "snap" / name / "common" / "icc_profiler_window"
    else:
        path = state_dir() / "window"
    path.mkdir(parents=True, exist_ok=True)
    return path


def open_window(url: str, use_browser: bool) -> subprocess.Popen | None:
    """Open the app window; returns the window's process when there is one to watch."""
    browser = None if use_browser else find_chromium()
    if browser is None:
        if not use_browser:
            log.warning("no Chromium-based browser found; opening the default browser")
        webbrowser.open(url)
        return None
    args = [browser, f"--app={url}", f"--user-data-dir={browser_profile_dir(browser)}",
            "--no-first-run", "--no-default-browser-check", "--disable-sync", "--window-size=1400,950",
            f"--class={APP_TITLE}"]
    log.info("opening window: %s", browser)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=flags, start_new_session=os.name != "nt")
    except OSError as exc:
        log.warning("could not start %s (%s); opening the default browser", browser, exc)
        webbrowser.open(url)
        return None


# --------------------------------------------------------------------------- instance

def running_instance() -> str | None:
    """Base URL of an instance already serving this jobs folder, if any."""
    try:
        info = json.loads(instance_file().read_text())
        url = f"http://127.0.0.1:{int(info['port'])}"
        with urllib.request.urlopen(f"{url}/__desktop/ping", timeout=2) as resp:
            if json.load(resp).get("token") == info.get("token"):
                return url
    except (OSError, ValueError, KeyError):
        pass
    return None


def listen_socket(port: int) -> socket.socket:
    """A socket on 127.0.0.1 (this PC only): `port`, or PREFERRED_PORT, or any free one."""
    for candidate in ([port] if port else [PREFERRED_PORT, 0]):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: never share the port
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", candidate))
        except OSError:
            sock.close()
            if candidate == port and port:
                raise
            continue
        sock.set_inheritable(False)
        return sock
    raise OSError("no free port")


# --------------------------------------------------------------------------- Linux menu

def install_menu_entry() -> Path:
    """Add ICC Profiler to the Linux applications menu (this user only).

    The portable Start_Linux.sh exports ICC_LAUNCHER; from a source checkout
    the entry runs this module with the current Python.
    """
    launcher = os.environ.get("ICC_LAUNCHER")
    if launcher:
        exec_line, workdir = f'bash "{launcher}"', Path(launcher).parent
    else:
        exec_line, workdir = f'"{sys.executable}" -m icc_profiler.desktop', Path(__file__).resolve().parents[1]
    icon = Path(__file__).resolve().parent / "webapp" / "static" / "images" / "app_icon.png"
    apps = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    entry = apps / "icc-profiler.desktop"
    entry.write_text(
        "[Desktop Entry]\nType=Application\nName=ICC Profiler\n"
        "Comment=Build custom ICC printer profiles\n"
        f"Exec={exec_line}\nPath={workdir}\nIcon={icon}\nTerminal=false\nCategories=Graphics;\n"
        f"StartupWMClass={APP_TITLE}\n"
    )
    entry.chmod(0o755)
    return entry


# --------------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ICC Profiler desktop app")
    parser.add_argument("--browser", action="store_true", help="open in the default browser, not an app window")
    parser.add_argument("--port", type=int, default=0, help=f"port (default: {PREFERRED_PORT}, or any free one)")
    parser.add_argument("--install-menu", action="store_true",
                        help="Linux: add ICC Profiler to the applications menu, then exit")
    args = parser.parse_args(argv)

    if args.install_menu:
        print(f"Added to the applications menu: {install_menu_entry()}")
        return 0
    log_path = setup_logging()
    try:
        return run(args)
    except Exception:  # noqa: BLE001 - last resort: tell the user instead of vanishing
        log.exception("ICC Profiler stopped with an error")
        show_error(f"ICC Profiler stopped with an error:\n\n{traceback.format_exc(limit=3)}\n"
                   f"Details: {log_path}")
        return 1


def run(args) -> int:
    existing = running_instance()
    if existing:
        log.info("already running at %s: opening another window", existing)
        open_window(f"{existing}/", args.browser)
        return 0

    os.environ["ICC_PROFILER_DESKTOP"] = "1"  # base.html loads desktop.js
    import uvicorn

    from icc_profiler.webapp.app import app

    pages = Pages()
    add_desktop_routes(app, pages)
    sock = listen_socket(args.port)
    port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, name="engine", daemon=True)
    thread.start()
    for _ in range(200):
        if server.started or not thread.is_alive():
            break
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("the engine did not start")

    inst = instance_file()
    inst.write_text(json.dumps({"port": port, "token": TOKEN, "pid": os.getpid()}))
    log.info("engine on %s, jobs in %s", url, os.environ.get("ICC_PROFILER_JOBS_ROOT", "(default)"))

    from icc_profiler.webapp import tasks

    try:
        started = time.monotonic()
        open_window(f"{url}/", args.browser)
        closed_reason = None
        closed_at = 0.0
        while thread.is_alive():
            time.sleep(1)
            if closed_reason is None:
                if pages.all_closed():
                    closed_reason = "last window closed"
                elif not pages.ever_opened.is_set() and time.monotonic() - started > FIRST_PAGE_TIMEOUT_S:
                    closed_reason = "no window opened"
                if closed_reason:
                    log.info(closed_reason)
                    closed_at = time.monotonic() + GOODBYE_GRACE_S
            elif pages.last_beat > closed_at and not pages.all_closed():
                # A window was opened again (second start) while a stage ran.
                log.info("a window was opened again")
                closed_reason = None
                continue
            if closed_reason:
                # Don't kill a running colprof: let the stage finish and save.
                if tasks.any_busy():
                    continue
                break
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if json.loads(inst.read_text()).get("token") == TOKEN:
                inst.unlink()
        except (OSError, ValueError):
            pass
        server.should_exit = True
        thread.join(timeout=10)
    log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
