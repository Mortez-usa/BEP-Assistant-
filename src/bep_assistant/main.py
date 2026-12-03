"""Entry point: starts the local server and opens the app window."""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
import webbrowser

from . import APP_NAME, __version__
from .paths import sub


def _fix_std_streams() -> None:
    # In a windowed (no console) build these are None, and libraries that print would crash.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(sub("logs") / "app.log", encoding="utf-8")],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


LOCK_NAME = "instance.json"


def _existing_instance() -> str | None:
    """URL of an already running instance (so a second launch doesn't load the model twice)."""
    import json

    import httpx

    from .paths import data_dir

    try:
        info = json.loads((data_dir() / LOCK_NAME).read_text(encoding="utf-8"))
        r = httpx.get(f"http://127.0.0.1:{info['port']}/api/state", headers={"X-App-Token": info["token"]}, timeout=2)
        if r.status_code == 200:
            return f"http://127.0.0.1:{info['port']}/?t={info['token']}"
    except Exception:
        pass
    return None


APP_USER_MODEL_ID = "BEPAssistant.App"  # must match AppUserModelID of the installer's shortcuts


def _windows_identity() -> None:
    """Group our window under the app's own taskbar icon instead of Python's."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:
            pass


def _set_window_icon(window) -> None:
    """Replace the default Python icon in the window's title bar (Windows / WinForms only)."""
    if sys.platform != "win32":
        return
    try:
        from .paths import package_dir

        ico = package_dir() / "ui" / "app.ico"
        import clr  # noqa: F401  (pythonnet, used by pywebview on Windows)
        from System import Action
        from System.Drawing import Icon

        form = window.native
        form.Invoke(Action(lambda: setattr(form, "Icon", Icon(str(ico)))))
    except Exception:
        logging.debug("could not set window icon", exc_info=True)


def _initial_size(webview) -> tuple[int, int]:
    """Open at a size that fits the screen (laptops at 125-150 % scaling have ~1280x720 to spare)."""
    try:
        scr = webview.screens[0]
        return max(900, min(1440, int(scr.width * 0.9))), max(560, min(900, int(scr.height * 0.85)))
    except Exception:
        return 1200, 720


def _create_window(url: str):
    import webview

    width, height = _initial_size(webview)
    window = webview.create_window(APP_NAME, url, width=width, height=height, min_size=(900, 560))
    try:
        window.events.shown += lambda: _set_window_icon(window)
    except Exception:
        pass
    return webview


def _open_window_only(url: str, mode: str) -> None:
    if mode == "window":
        try:
            _create_window(url).start()
            return
        except Exception:
            logging.exception("native window unavailable")
    if mode != "headless":
        webbrowser.open(url)


def _tell_user(message: str) -> None:
    logging.info(message)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x40)   # information icon
            return
        except Exception:
            pass
    print(message, flush=True)


def run_app(mode: str, port: int | None) -> None:
    import json

    import uvicorn

    from .paths import data_dir
    from .web import AppState, build_app

    from .updater import update_in_progress
    if update_in_progress():
        _tell_user("BEP Assistant is finishing an update. Please open it again in a minute.")
        return

    existing = None if port else _existing_instance()
    if existing:
        logging.info("another instance is running; opening a window onto it")
        _open_window_only(existing, mode)
        return

    state = AppState()
    state.port = port or _free_port()
    app = build_app(state)
    config = uvicorn.Config(app, host="127.0.0.1", port=state.port, log_config=None, access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="web", daemon=True)
    thread.start()
    for _ in range(300):
        if server.started or not thread.is_alive():
            break
        time.sleep(0.05)
    if not server.started:
        raise SystemExit("The local app server failed to start; see the log in " + str(sub("logs")))
    url = f"http://127.0.0.1:{state.port}/?t={state.token}"
    logging.info("serving %s", url.split("?")[0])
    lock = data_dir() / LOCK_NAME
    lock.write_text(json.dumps({"port": state.port, "token": state.token}), encoding="utf-8")

    def shutdown():
        server.should_exit = True


    opened_window = False
    if mode == "window":
        try:
            webview = _create_window(url)
            opened_window = True
            webview.start()
        except Exception:
            logging.exception("native window unavailable; falling back to the web browser")
            opened_window = False
    if not opened_window:
        state.on_quit = shutdown
        if mode != "headless":
            webbrowser.open(url)
        else:
            print(url, flush=True)
        try:
            while thread.is_alive():
                thread.join(0.5)
        except KeyboardInterrupt:
            pass
    shutdown()
    thread.join(timeout=20)
    # a downloaded update is installed silently now that the app is closed
    state.updater.apply_on_exit()
    try:
        if json.loads(lock.read_text(encoding="utf-8")).get("token") == state.token:
            lock.unlink()
    except (OSError, ValueError):
        pass


def main(argv: list[str] | None = None) -> None:
    _fix_std_streams()
    _windows_identity()
    parser = argparse.ArgumentParser(prog="bep-assistant", description=f"{APP_NAME} {__version__}")
    parser.add_argument("--browser", action="store_true", help="open in the web browser instead of a window")
    parser.add_argument("--headless", action="store_true", help="no window; print the URL (for testing)")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)

    _setup_logging()
    run_app("headless" if args.headless else "browser" if args.browser else "window", args.port)


if __name__ == "__main__":
    main()
