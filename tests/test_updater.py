"""Automatic app updates from GitHub releases, against a fake GitHub API."""
import asyncio
import hashlib
import json
import os
import socket
import threading
import time

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from bep_assistant import __version__
from bep_assistant import updater as up

INSTALLER = b"MZ fake installer " * 50000
RELEASE = {}
HITS = []


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def latest(request):
    HITS.append("latest")
    if RELEASE.get("_404"):
        return Response(status_code=404)
    return JSONResponse({k: v for k, v in RELEASE.items() if not k.startswith("_")})


async def asset(request):
    return Response(RELEASE.get("_payload", INSTALLER))


@pytest.fixture(scope="module")
def gh():
    port = free_port()
    app = Starlette(routes=[Route("/latest", latest), Route("/asset.exe", asset)])
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}"


def bump(v, i=-1):
    parts = [int(x) for x in v.split(".")]
    parts[i] += 1
    return ".".join(map(str, parts))


NEWER = bump(__version__)


def release(gh, version=NEWER, *, payload=INSTALLER, prerelease=False):
    RELEASE.clear()
    RELEASE.update({
        "tag_name": "v" + version, "body": "**New:** faster\n- one", "draft": False, "prerelease": prerelease,
        "assets": [{"name": "notes.txt", "browser_download_url": gh + "/nope", "size": 1},
                   {"name": f"BEP-Assistant-Setup-{version}.exe", "browser_download_url": gh + "/asset.exe",
                    "size": len(INSTALLER), "digest": "sha256:" + hashlib.sha256(INSTALLER).hexdigest()}],
        "_payload": payload})


@pytest.fixture
def env(monkeypatch, tmp_path, gh):
    monkeypatch.setenv("BEP_ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BEP_ASSISTANT_UPDATE_URL", gh + "/latest")     # also enables installing off Windows
    monkeypatch.setattr(up, "API_URL", gh + "/latest")
    monkeypatch.setattr(up.dl, "_system_proxy", lambda: None)
    monkeypatch.setattr(up.dl, "_ssl_context", lambda: False)
    HITS.clear()
    return gh


def run(coro):
    return asyncio.run(coro)


async def settle(u, states=("ready", "error"), timeout=5):
    for _ in range(int(timeout / 0.05)):
        if u.status in states:
            return
        await asyncio.sleep(0.05)


def updates_dir():
    from bep_assistant.paths import sub
    return sub("updates")


def test_version_compare():
    assert up.is_newer("1.1.1", "1.1.0") and up.is_newer("v1.2", "1.1.9") and up.is_newer("2.0.0", "1.10.3")
    assert not up.is_newer("1.1.0", "1.1.0") and not up.is_newer("1.0.9", "1.1.0") and not up.is_newer("1.1", "1.1.0")


def test_new_release_downloads_in_background_and_waits_for_close(env):
    release(env)

    async def go():
        u = up.Updater()
        st = await u.check(quiet=True)
        assert st["status"] == "downloading"        # starts by itself, no button
        await settle(u)
        return u
    u = run(go())
    assert u.status == "ready" and u.latest["version"] == NEWER
    d = updates_dir()
    assert (d / f"BEP-Assistant-Setup-{NEWER}.exe").read_bytes() == INSTALLER
    assert json.loads((d / "pending.json").read_text())["version"] == NEWER
    assert up.Updater().status == "ready"           # still waiting after a restart


def test_same_version_prerelease_or_no_release_is_current(env):
    for setup in (lambda: release(env, __version__), lambda: release(env, prerelease=True),
                  lambda: RELEASE.update({"_404": True})):
        setup()
        assert run(up.Updater().check())["status"] == "current"


def test_installs_silently_when_the_app_closes(env, monkeypatch):
    release(env)
    launched = []
    monkeypatch.setattr(up.subprocess, "Popen", lambda args, **kw: launched.append(args))

    async def go():
        u = up.Updater()
        assert not u.apply_on_exit()                # nothing downloaded yet: nothing to do
        await u.check(quiet=True)
        await settle(u)
        return u
    u = run(go())
    assert u.apply_on_exit()
    args = launched[0]
    assert args[0].endswith(f"BEP-Assistant-Setup-{NEWER}.exe") and "/VERYSILENT" in args
    assert f"/WAITPID={os.getpid()}" in args and "/RELAUNCH=1" not in args
    assert up.update_in_progress()                  # a second launch meanwhile is held back


def test_tells_the_user_once_after_the_update(env):
    d = updates_dir()
    (d / "last_version.txt").write_text("1.0.0")
    (d / "pending.json").write_text(json.dumps({"version": __version__, "notes": "- better", "name": "x.exe"}))
    (d / "x.exe").write_bytes(b"old installer")
    u = up.Updater()
    assert u.just_updated == {"from": "1.0.0", "to": __version__, "notes": "- better", "seen": False}
    assert not (d / "x.exe").exists() and not (d / "pending.json").exists()     # tidied up
    u.mark_seen()
    assert u.state()["just_updated"]["seen"] is True
    assert up.Updater().just_updated is None        # next start: no message again


def test_corrupted_download_is_refused_and_retried_later(env):
    release(env, payload=b"X" * len(INSTALLER))     # right size, wrong content

    async def go():
        u = up.Updater()
        await u.check(quiet=True)
        await settle(u)
        return u
    u = run(go())
    assert u.status == "error" and "checksum" in u.error and not u.apply_on_exit()
    retry_at = u._last_check() + up.CHECK_INTERVAL_S
    assert retry_at - time.time() < 6 * 3600 + 5    # tried again in about 6 hours, not 3 days


def test_checks_every_three_days(env, monkeypatch):
    release(env, __version__)
    monkeypatch.setattr(up, "AUTO_CHECK_FIRST_S", 0)
    monkeypatch.setattr(up, "WAKE_EVERY_S", 0.05)

    async def go(last):
        (updates_dir() / "last_check.txt").write_text(str(last))
        HITS.clear()
        u = up.Updater()
        u.start_auto()
        await asyncio.sleep(0.4)
        u._auto.cancel()
        return len(HITS)
    assert run(go(time.time() - 3600)) == 0                     # checked an hour ago: wait
    assert run(go(time.time() - 3 * 24 * 3600 - 60)) == 1       # 3 days ago: check once


def test_unreachable_github_is_silent_in_background(monkeypatch, tmp_path):
    monkeypatch.setenv("BEP_ASSISTANT_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setattr(up, "API_URL", "http://127.0.0.1:9/latest")
    u = up.Updater()
    assert run(u.check(quiet=True))["status"] == "idle" and u.error is None
    st = run(u.check())
    assert st["status"] == "error" and "Could not reach" in st["error"]


def test_in_progress_marker_expires(env):
    flag = updates_dir() / up.INSTALLING_FLAG
    flag.write_text("x")
    assert up.update_in_progress()
    old = time.time() - up.INSTALL_GRACE_S - 5
    os.utime(flag, (old, old))
    assert not up.update_in_progress() and not flag.exists()


def test_routes(env, monkeypatch):
    from starlette.testclient import TestClient
    from bep_assistant.web import AppState, build_app
    monkeypatch.setenv("BEP_ASSISTANT_ENGINE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("BEP_ASSISTANT_NO_OPEN", "1")
    release(env, __version__)
    st = AppState()
    with TestClient(build_app(st), base_url="http://127.0.0.1") as c:
        H = {"X-App-Token": st.token}
        assert c.get("/api/state", headers=H).json()["update"]["status"] == "idle"
        assert c.post("/api/update/check", json={}, headers=H).json()["status"] == "current"
        assert c.post("/api/update/seen", json={}, headers=H).status_code == 200
        assert c.post("/api/update/page", json={}, headers=H).json() == {"ok": True}
        assert c.post("/api/update/check", json={}).status_code == 403
        assert c.post("/api/update/install", json={}, headers=H).status_code in (404, 405)   # no manual install
