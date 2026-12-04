"""Robust one-time model download for company networks.

Tried in order, each resumable and each verified with the official SHA-256:
  1. A copy the user already downloaded in a browser (Downloads / Desktop folders).
  2. Python HTTP client using the Windows certificate store (works behind SSL inspection) and the
     proxy configured in Windows.
  3. Windows' own networking stack via PowerShell/.NET: system proxy including PAC scripts and
     signed-in (NTLM/Kerberos) proxy authentication - the same path the user's browser takes.
For every method the official Hugging Face URL is tried first, then two public mirrors.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import shutil
import ssl
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Callable

import httpx

log = logging.getLogger(__name__)

MODEL_FILE = "Qwen3.6-35B-A3B-UD-Q4_K_M.gguf"
MODEL_SIZE = 22134528992
MODEL_SHA256 = "ac0e2c1189e055faa36eff361580e79c5bd6f8e76bffb4ce547f167d53e31a61"
URLS = [
    "https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF/resolve/main/" + MODEL_FILE,
    "https://hf-mirror.com/unsloth/Qwen3.6-35B-A3B-GGUF/resolve/main/" + MODEL_FILE,
    "https://www.modelscope.cn/models/unsloth/Qwen3.6-35B-A3B-GGUF/resolve/master/" + MODEL_FILE,
]
# Models used by earlier versions (newest first). If one is on the PC, the app keeps using it while
# the new model downloads in the background, then switches over and deletes it.
LEGACY_MODELS = [
    ("Qwen3.5-4B-Q4_K_M.gguf", 2740937888),               # 1.1.x
    ("Qwen3-4B-Instruct-2507-Q4_K_M.gguf", 2497281120),   # up to 1.0.8
]
DISK_MARGIN = 2 << 30   # keep at least 2 GB free on the drive after the download
BROWSER_URL = URLS[0]

Progress = Callable[[int, str], None]   # (bytes on disk, phase text)


class DownloadError(Exception):
    pass


def browser_download_locations() -> list[Path]:
    home = Path.home()
    dirs = [home / "Downloads", home / "Desktop", home / "Documents"]
    if sys.platform == "win32":
        try:  # the real Downloads folder (may be redirected, e.g. to OneDrive)
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders")
            dirs.insert(0, Path(winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")[0]))
        except OSError:
            pass
    return [d / MODEL_FILE for d in dirs]


def sha256_of(path: Path, progress: Progress | None = None) -> str:
    h = hashlib.sha256()
    done = 0
    with open(path, "rb") as f:
        while chunk := f.read(8 << 20):
            h.update(chunk)
            done += len(chunk)
            if progress and done % (256 << 20) < (8 << 20):
                progress(done, "verifying")
    return h.hexdigest()


def verified(path: Path, progress: Progress | None = None) -> bool:
    try:
        if path.stat().st_size != MODEL_SIZE:
            return False
    except OSError:
        return False
    return sha256_of(path, progress) == MODEL_SHA256


def _ssl_context():
    """Trust the Windows certificate store (company SSL-inspection roots), fall back to certifi."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return True


def _system_proxy() -> str | None:
    """Proxy from environment or the Windows 'Internet Settings' (manual proxy; PAC is handled by method 3)."""
    proxies = urllib.request.getproxies()
    return proxies.get("https") or proxies.get("http")


async def _httpx_download(url: str, part: Path, progress: Progress) -> None:
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    proxy = _system_proxy()
    async with httpx.AsyncClient(follow_redirects=True, verify=_ssl_context(), proxy=proxy, trust_env=True,
                                 timeout=httpx.Timeout(30, read=90),
                                 headers={"User-Agent": "BEPAssistant/1.0"}) as c:
        async with c.stream("GET", url, headers=headers) as r:
            if r.status_code == 416:
                return
            if r.status_code not in (200, 206):
                raise DownloadError(f"HTTP {r.status_code} from {httpx.URL(url).host}")
            if r.status_code == 200:
                have = 0
            with open(part, "ab" if have else "wb") as f:
                done = have
                async for chunk in r.aiter_bytes(1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    progress(done, "downloading")


PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$url = '__URL__'; $out = '__OUT__'
$have = 0; if (Test-Path -LiteralPath $out) { $have = (Get-Item -LiteralPath $out).Length }
$req = [Net.HttpWebRequest]::Create($url)
$proxy = [Net.WebRequest]::GetSystemWebProxy()
$proxy.Credentials = [Net.CredentialCache]::DefaultNetworkCredentials
$req.Proxy = $proxy
$req.UseDefaultCredentials = $true
$req.AllowAutoRedirect = $true
$req.UserAgent = 'BEPAssistant/1.0'
$req.Timeout = 60000; $req.ReadWriteTimeout = 120000
if ($have -gt 0) { $req.AddRange([long]$have) }
try { $resp = $req.GetResponse() } catch [Net.WebException] {
  if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 416) { [Console]::Out.WriteLine("DONE $have"); exit 0 }
  throw
}
$mode = [IO.FileMode]::Append
if ([int]$resp.StatusCode -eq 200) { $have = 0; $mode = [IO.FileMode]::Create }
$fs = New-Object IO.FileStream($out, $mode, [IO.FileAccess]::Write)
$s = $resp.GetResponseStream(); $buf = New-Object byte[] 1048576; $done = $have; $last = [DateTime]::Now
while (($n = $s.Read($buf, 0, $buf.Length)) -gt 0) {
  $fs.Write($buf, 0, $n); $done += $n
  if (([DateTime]::Now - $last).TotalMilliseconds -gt 400) { [Console]::Out.WriteLine("PROGRESS $done"); [Console]::Out.Flush(); $last = [DateTime]::Now }
}
$fs.Close(); $s.Close(); $resp.Close()
[Console]::Out.WriteLine("DONE $done")
"""


async def _powershell_download(url: str, part: Path, progress: Progress) -> None:
    if sys.platform != "win32":
        raise DownloadError("Windows networking is only available on Windows")
    script = PS_SCRIPT.replace("__URL__", url.replace("'", "''")).replace("__OUT__", str(part).replace("'", "''"))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    exe = shutil.which("powershell") or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    proc = await asyncio.create_subprocess_exec(
        exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    async for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if line.startswith(("PROGRESS ", "DONE ")):
            progress(int(line.split()[1]), "downloading")
    err = (await proc.stderr.read()).decode("utf-8", "replace")
    if await proc.wait() != 0:
        msg = next((l.strip() for l in err.splitlines() if "Exception" in l or ":" in l), err.strip())[:300]
        raise DownloadError(msg or "PowerShell download failed")


def _short(exc: Exception) -> str:
    text = str(exc) or type(exc).__name__
    if "CERTIFICATE_VERIFY_FAILED" in text or "certificate verify failed" in text:
        return "secure connection was blocked (company SSL inspection)"
    if "ProxyError" in type(exc).__name__ or "407" in text:
        return "the company proxy refused the connection"
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return f"could not connect ({text[:80]})"
    return text[:160]


async def obtain_model(target: Path, progress: Progress) -> Path:
    """Get a verified model file at `target`. Raises DownloadError with the reasons for each failure."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(".part")

    # 1. a copy the user downloaded with the browser
    for cand in browser_download_locations():
        if cand.is_file() and cand.stat().st_size == MODEL_SIZE:
            progress(MODEL_SIZE, "verifying")
            if await asyncio.to_thread(verified, cand, progress):
                await asyncio.to_thread(_move, cand, target)
                return target

    check_free_space(target, part)
    methods = [("direct", _httpx_download)]
    if sys.platform == "win32":
        methods.append(("windows", _powershell_download))
    errors: list[str] = []
    for name, method in methods:
        for url in URLS:
            host = httpx.URL(url).host
            for attempt in range(2):
                try:
                    progress(part.stat().st_size if part.exists() else 0, "downloading")
                    await method(url, part, progress)
                    size = part.stat().st_size if part.exists() else 0
                    if size != MODEL_SIZE:
                        raise DownloadError(f"incomplete ({size} of {MODEL_SIZE} bytes)")
                    progress(size, "verifying")
                    if await asyncio.to_thread(verified, part, progress):
                        part.replace(target)
                        return target
                    part.unlink(missing_ok=True)  # corrupted: start over from the next source
                    raise DownloadError("checksum mismatch")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    reason = _short(exc)
                    log.warning("model download via %s from %s failed: %r", name, host, exc)
                    if attempt == 1 or isinstance(exc, DownloadError) and "HTTP 4" in str(exc):
                        errors.append(f"{host} ({name}): {reason}")
                        break
                    await asyncio.sleep(2)
    raise DownloadError("; ".join(dict.fromkeys(errors)) or "download failed")


def check_free_space(target: Path, part: Path) -> None:
    """The model is large: say clearly when the drive is too full instead of failing half-way."""
    have = part.stat().st_size if part.exists() else 0
    try:
        free = shutil.disk_usage(target.parent).free
    except OSError:
        return
    need = MODEL_SIZE - have + DISK_MARGIN
    if free < need:
        drive = target.anchor or str(target.parent)
        raise DownloadError(f"not enough free disk space on {drive} - the offline AI needs about "
                            f"{need / 1e9:.1f} GB free (now {free / 1e9:.1f} GB)")


def _move(src: Path, dst: Path) -> None:
    try:
        os.replace(src, dst)
    except OSError:  # different drive
        shutil.copy2(src, dst)
