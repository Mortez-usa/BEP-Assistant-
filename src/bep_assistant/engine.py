"""The app's single built-in AI: a local llama.cpp server running one fixed model.

The model is never named in the UI. It is downloaded once (resumable) on first start, unless the
installer already placed it next to the app.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .paths import find_llama_server, install_root, sub

log = logging.getLogger(__name__)

from .downloader import (BROWSER_URL, MODEL_FILE, MODEL_SIZE, DownloadError,  # noqa: F401
                         browser_download_locations, obtain_model, verified)

AUTO_CHECK_S = 5      # look for a finished browser download this often
AUTO_RETRY_S = 120    # retry the automatic download this often

CONTEXT = 16384   # shared by 2 parallel slots: 8192 tokens each (prompts are ~1-3k thanks to retrieval)
PARALLEL = 2      # chat stays responsive while a document is being analyzed


def _chosen_path_file() -> Path:
    return sub("model") / "chosen_path.txt"


def model_candidates() -> list[Path]:
    env = os.environ.get("BEP_ASSISTANT_MODEL")
    paths = [Path(env)] if env else []
    try:
        paths.append(Path(_chosen_path_file().read_text(encoding="utf-8").strip()))
    except OSError:
        pass
    return paths + [install_root() / "model" / MODEL_FILE, sub("model") / MODEL_FILE]


def installed_model() -> Path | None:
    for p in model_candidates():
        if p.is_file() and (p.stat().st_size == MODEL_SIZE or os.environ.get("BEP_ASSISTANT_MODEL")):
            return p
    return None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Engine:
    """States: download → starting → ready (or error). Everything runs on the server's event loop."""

    def __init__(self):
        self.status = "idle"
        self.error: str | None = None
        self.downloaded = 0
        self.total = MODEL_SIZE
        self.gpu: bool | None = None
        self.phase = ""
        self._watch_task: asyncio.Task | None = None
        self.port: int | None = None
        self.proc: subprocess.Popen | None = None
        self.ready = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._log = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def state(self) -> dict:
        pct = int(100 * self.downloaded / self.total) if self.total else 0
        return {"status": self.status, "error": self.error, "progress": pct, "phase": self.phase,
                "downloaded": self.downloaded, "total": self.total, "gpu": self.gpu,
                "browser_url": BROWSER_URL, "file_name": MODEL_FILE}

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self.error = None
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        override = os.environ.get("BEP_ASSISTANT_ENGINE_URL")  # tests / external OpenAI-compatible server
        if override:
            self.port = None
            self.status = "ready"
            self.ready.set()
            return
        try:
            model = installed_model()
            if model is None:
                model = await self._download()
            await self._start_server(model)
        except Exception as exc:
            log.exception("engine failed")
            self.status, self.error = "error", str(exc) or type(exc).__name__
            self.stop()
            if installed_model() is None and not self._watch_task:
                self._watch_task = asyncio.create_task(self._auto_retry())

    async def _auto_retry(self) -> None:
        """After a blocked download, keep trying without user action:
        - every few seconds: has the user finished a browser download into Downloads?
        - every 2 minutes: try the automatic download again (e.g. after joining VPN)."""
        try:
            waited = 0
            while self.status == "error":
                await asyncio.sleep(AUTO_CHECK_S)
                waited += AUTO_CHECK_S
                found = any(p.is_file() and p.stat().st_size == MODEL_SIZE for p in browser_download_locations())
                if found or waited >= AUTO_RETRY_S:
                    waited = 0
                    if self._task and not self._task.done():
                        continue
                    self._task = asyncio.create_task(self._run())
                    await self._task
        finally:
            self._watch_task = None

    async def _download(self) -> Path:
        self.status = "download"
        self.phase = "downloading"

        def progress(done: int, phase: str) -> None:
            self.downloaded, self.phase = done, phase

        try:
            return await obtain_model(sub("model") / MODEL_FILE, progress)
        except DownloadError as exc:
            raise RuntimeError(f"Could not download the offline AI. Details: {exc}") from exc

    async def use_file(self, path: Path) -> None:
        """Use a model file the user picked (verified first)."""
        if self._task and not self._task.done():
            self._task.cancel()
        self.status, self.error, self.phase = "download", None, "verifying"
        self.downloaded = 0
        ok = await asyncio.to_thread(verified, path, lambda d, ph: setattr(self, "downloaded", d))
        if not ok:
            self.status = "error"
            self.error = "That file is not the correct AI model file (size or checksum does not match)."
            return
        _chosen_path_file().write_text(str(path), encoding="utf-8")
        self.start()

    async def _start_server(self, model: Path) -> None:
        exe = find_llama_server()
        if exe is None:
            raise RuntimeError("The AI engine files are missing. Please reinstall BEP Assistant.")
        self.status = "starting"
        last = ""
        for ngl in (999, 0):
            self.port = _free_port()
            threads = max(1, (os.cpu_count() or 4) - 1)
            cmd = [str(exe), "-m", str(model), "--host", "127.0.0.1", "--port", str(self.port),
                   "-c", str(CONTEXT), "--parallel", str(PARALLEL), "-ngl", str(ngl), "-t", str(threads), "--jinja"]
            log_path = sub("logs") / "engine.log"
            self._log = open(log_path, "ab")
            self._log.write(f"\n==== {time.ctime()} {' '.join(cmd)}\n".encode())
            self._log.flush()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            self.proc = subprocess.Popen(cmd, stdout=self._log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         creationflags=flags, cwd=str(exe.parent))
            _kill_with_app(self.proc)
            if await self._wait_healthy():
                self.gpu = ngl > 0 and self._log_mentions_gpu(log_path)
                self.status = "ready"
                self.ready.set()
                return
            last = f"engine exited (code {self.proc.poll()}); details in {log_path}"
            self.stop()
        raise RuntimeError(f"The offline AI could not start: {last}")

    async def _wait_healthy(self) -> bool:
        deadline = time.monotonic() + 600
        async with httpx.AsyncClient(timeout=5) as c:
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    return False
                try:
                    if (await c.get(f"http://127.0.0.1:{self.port}/health")).status_code == 200:
                        return True
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.4)
        return False

    @staticmethod
    def _log_mentions_gpu(path: Path) -> bool:
        try:
            tail = path.read_bytes()[-20000:].decode("utf-8", "replace").lower()
        except OSError:
            return False
        return any(k in tail for k in ("offloaded", "vulkan0", "cuda0")) and "offloaded 0/" not in tail

    def url(self) -> str:
        return os.environ.get("BEP_ASSISTANT_ENGINE_URL") or self.base_url

    def stop(self) -> None:
        self.ready.clear()
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None
        if self._log:
            self._log.close()
            self._log = None


# ---------------------------------------------------------------------------- Windows job object
_JOB = None


def _kill_with_app(proc: subprocess.Popen) -> None:
    """Windows: put the engine in a job object that is closed when this process ends.

    Then Windows itself ends the engine if the app crashes or is force-closed, so no orphaned
    llama-server.exe keeps its files locked (which would make the next update fail).
    """
    global _JOB
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount",
                        "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        if _JOB is None:
            job = k32.CreateJobObjectW(None, None)
            if not job:
                raise ctypes.WinError(ctypes.get_last_error())
            info = EXTENDED()
            info.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # Extended info
                raise ctypes.WinError(ctypes.get_last_error())
            _JOB = job                                               # kept open for the app's lifetime
        if not k32.AssignProcessToJobObject(_JOB, wintypes.HANDLE(int(proc._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
    except Exception:  # never stop the engine from starting because of this
        log.warning("could not tie the engine to the app's lifetime", exc_info=True)
