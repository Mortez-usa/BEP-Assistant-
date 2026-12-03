"""Automatic app updates from the GitHub releases page.

- The app checks the latest release on start and every few hours.
- A newer version is downloaded quietly in the background with the same company-network-proof
  methods as the AI download (Windows certificate store and proxy, then Windows' own networking)
  and verified against the checksum GitHub publishes.
- It is installed silently when the user closes the app (nothing interrupts their work).
- The next time the app opens it tells the user it was updated, with the release notes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

from . import __version__
from . import downloader as dl
from .paths import sub

log = logging.getLogger(__name__)

REPO = "Mortez-usa/BEP-Assistant-"
API_URL = os.environ.get("BEP_ASSISTANT_UPDATE_URL") or f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
ASSET_RE = re.compile(r"^BEP-Assistant-Setup-[\d.]+\.exe$", re.I)
AUTO_CHECK_FIRST_S = 20          # first look shortly after start
CHECK_INTERVAL_S = 3 * 24 * 3600  # check GitHub every 3 days (remembered across restarts)
WAKE_EVERY_S = 3600              # while open, see once an hour whether a check is due
INSTALLING_FLAG = "installing"   # present while the installer runs (the installer removes it)
INSTALL_GRACE_S = 300


def parse_version(text: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", (text or "").split("-")[0])
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def is_newer(candidate: str, current: str = __version__) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def update_in_progress() -> bool:
    """True while an update is being installed (the app should not start meanwhile)."""
    flag = sub("updates") / INSTALLING_FLAG
    try:
        if time.time() - flag.stat().st_mtime < INSTALL_GRACE_S:
            return True
        flag.unlink()                      # stale (e.g. the PC was switched off): ignore it
    except OSError:
        pass
    return False


def can_install() -> bool:
    return sys.platform == "win32" or bool(os.environ.get("BEP_ASSISTANT_UPDATE_URL"))


class Updater:
    """States: idle → checking → current | downloading → ready (installs when the app closes) | error."""

    def __init__(self):
        self.status = "idle"
        self.error: str | None = None
        self.latest: dict | None = None      # {version, notes, url, name, size, sha256, published}
        self.progress = 0
        self.checked_at: float | None = None
        self.just_updated: dict | None = None  # {from, to, notes, seen}
        self._task: asyncio.Task | None = None
        self._auto: asyncio.Task | None = None
        self._load_disk_state()
        self.checked_at = self._last_check() or None

    # ------------------------------------------------------------------ persistence
    def _load_disk_state(self) -> None:
        d = sub("updates")
        pending_file = d / "pending.json"
        try:
            pending = json.loads(pending_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pending = None
        # did an update happen since the last run?
        try:
            last = (d / "last_version.txt").read_text(encoding="utf-8").strip()
        except OSError:
            last = ""
        if last and is_newer(__version__, last):
            notes = pending.get("notes", "") if pending and pending.get("version") == __version__ else ""
            self.just_updated = {"from": last, "to": __version__, "notes": notes, "seen": False}
        try:
            (d / "last_version.txt").write_text(__version__, encoding="utf-8")
        except OSError:
            pass
        # a downloaded update still waiting to be installed?
        if pending and is_newer(pending.get("version", "")) and (d / pending.get("name", "?")).is_file():
            self.latest, self.status, self.progress = pending, "ready", 100
            return
        # otherwise tidy up: installed or outdated downloads
        for f in d.iterdir():
            if f.suffix.lower() in (".exe", ".part") or f.name == "pending.json":
                try:
                    f.unlink()
                except OSError:
                    pass

    def state(self) -> dict:
        return {"status": self.status, "error": self.error, "current": __version__, "latest": self.latest,
                "progress": self.progress, "checked_at": self.checked_at, "page": RELEASES_PAGE,
                "just_updated": self.just_updated, "auto": can_install()}

    def mark_seen(self) -> None:
        if self.just_updated:
            self.just_updated["seen"] = True

    # ------------------------------------------------------------------ checking + background download
    def start_auto(self) -> None:
        if self._auto is None:
            self._auto = asyncio.create_task(self._auto_loop())

    def _last_check(self) -> float:
        try:
            return float((sub("updates") / "last_check.txt").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0.0

    async def _auto_loop(self) -> None:
        await asyncio.sleep(AUTO_CHECK_FIRST_S)
        while True:
            if self.status not in ("downloading", "ready") and time.time() - self._last_check() >= CHECK_INTERVAL_S:
                await self.check(quiet=True)
            await asyncio.sleep(WAKE_EVERY_S)

    async def check(self, quiet: bool = False) -> dict:
        if self.status in ("checking", "downloading"):
            return self.state()
        before = self.status
        self.status, self.error = "checking", None
        try:
            rel = await self._fetch_latest()
            self.checked_at = time.time()
            try:
                (sub("updates") / "last_check.txt").write_text(str(self.checked_at), encoding="utf-8")
            except OSError:
                pass
        except Exception as exc:
            log.info("update check failed: %s", exc)
            # a background check that fails is retried later without bothering anyone
            self.status = before if before in ("ready", "current") else ("idle" if quiet else "error")
            self.error = None if quiet else f"Could not reach the updates page ({str(exc)[:240]})."
            return self.state()
        if not rel or not is_newer(rel["version"]):
            self.status = "current"
        elif before == "ready" and self.latest and self.latest.get("version") == rel["version"]:
            self.status = "ready"              # already downloaded, waiting for the app to close
        elif can_install():
            self.latest = rel
            self._task = asyncio.create_task(self._download(rel))
            self.status = "downloading"
        else:
            self.latest, self.status = rel, "available"   # not Windows: point to the download page
        return self.state()

    async def _fetch_latest(self) -> dict | None:
        try:
            async with httpx.AsyncClient(follow_redirects=True, verify=dl._ssl_context(), proxy=dl._system_proxy(),
                                         trust_env=True, timeout=httpx.Timeout(20, read=30),
                                         headers={"User-Agent": "BEPAssistant/" + __version__,
                                                  "Accept": "application/vnd.github+json"}) as c:
                r = await c.get(API_URL)
            if r.status_code == 404:
                return None                    # no release published yet
            if r.status_code != 200:
                raise dl.DownloadError(f"HTTP {r.status_code} from {httpx.URL(API_URL).host}")
            data = r.json()
        except (httpx.HTTPError, dl.DownloadError, ValueError) as first:
            if sys.platform != "win32":
                raise
            # company networks: ask Windows' own networking (proxy scripts, proxy sign-in)
            tmp = sub("updates") / "latest.json"
            tmp.unlink(missing_ok=True)
            try:
                await dl._powershell_download(API_URL, tmp, lambda *_: None)
                data = json.loads(tmp.read_text(encoding="utf-8-sig"))
            except Exception as second:
                raise dl.DownloadError(f"{dl._short(first)}; via Windows: {dl._short(second)}") from first
        return self._parse_release(data)

    @staticmethod
    def _parse_release(data: dict) -> dict | None:
        if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
            return None
        asset = next((a for a in data.get("assets", []) if ASSET_RE.match(a.get("name", ""))), None)
        if not asset:
            return None
        digest = asset.get("digest") or ""
        return {"version": (data.get("tag_name") or data.get("name") or "").lstrip("vV"),
                "notes": (data.get("body") or "").strip()[:4000],
                "url": asset.get("browser_download_url"), "name": asset["name"], "size": asset.get("size") or 0,
                "sha256": digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else "",
                "published": data.get("published_at") or ""}

    async def _download(self, rel: dict) -> None:
        d = sub("updates")
        target, part = d / rel["name"], d / (rel["name"] + ".part")
        self.progress = 0

        def progress(done: int, _phase: str) -> None:
            if rel["size"]:
                self.progress = min(99, int(100 * done / rel["size"]))

        try:
            if not (target.is_file() and await asyncio.to_thread(self._good, target, rel)):
                errors = []
                methods = [dl._httpx_download] + ([dl._powershell_download] if sys.platform == "win32" else [])
                for method in methods:
                    try:
                        await method(rel["url"], part, progress)
                        if await asyncio.to_thread(self._good, part, rel):
                            os.replace(part, target)
                            break
                        part.unlink(missing_ok=True)
                        errors.append("the downloaded file did not match the release (checksum)")
                    except Exception as exc:
                        errors.append(dl._short(exc))
                else:
                    raise dl.DownloadError("; ".join(errors))
            (d / "pending.json").write_text(json.dumps(rel), encoding="utf-8")
            self.status, self.progress = "ready", 100
        except Exception as exc:
            log.warning("update download failed: %s", exc)
            try:   # try again in about 6 hours rather than waiting for the next 3-day check
                (sub("updates") / "last_check.txt").write_text(
                    str(time.time() - CHECK_INTERVAL_S + 6 * 3600), encoding="utf-8")
            except OSError:
                pass
            self.status = "error"
            self.error = f"Could not download the update ({str(exc)[:200]}). It will be tried again later."

    @staticmethod
    def _good(path: Path, rel: dict) -> bool:
        if rel["size"] and path.stat().st_size != rel["size"]:
            return False
        if rel["sha256"]:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            return h.hexdigest() == rel["sha256"]
        return True

    # ------------------------------------------------------------------ install when the app closes
    def apply_on_exit(self) -> bool:
        """Called as the app closes: start the downloaded installer silently. Returns True if started."""
        if self.status != "ready" or not self.latest or not can_install():
            return False
        d = sub("updates")
        installer = d / self.latest["name"]
        if not installer.is_file():
            return False
        (d / INSTALLING_FLAG).write_text(self.latest["version"], encoding="utf-8")
        args = [str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", f"/WAITPID={os.getpid()}"]
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(args, close_fds=True, creationflags=flags, cwd=str(d))
            log.info("installing update %s on exit", self.latest["version"])
            return True
        except OSError:
            log.exception("could not start the update installer")
            (d / INSTALLING_FLAG).unlink(missing_ok=True)
            return False
