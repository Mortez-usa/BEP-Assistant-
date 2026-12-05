import asyncio
import hashlib
import socket
import threading
import time

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route

from bep_assistant import downloader as dl

PAYLOAD = bytes(range(256)) * 8192  # 2 MiB fake model
HITS = []


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def good(request):
    HITS.append(("good", request.headers.get("range")))
    rng = request.headers.get("range")
    if rng:
        start = int(rng.split("=")[1].split("-")[0])
        if start >= len(PAYLOAD):
            return Response(status_code=416)
        return Response(PAYLOAD[start:], status_code=206)
    return Response(PAYLOAD)


async def blocked(request):
    HITS.append(("blocked", None))
    return Response("blocked by proxy", status_code=403)


async def corrupt(request):
    HITS.append(("corrupt", None))
    return Response(b"x" * len(PAYLOAD))


@pytest.fixture(scope="module")
def server():
    port = free_port()
    app = Starlette(routes=[Route("/good", good), Route("/blocked", blocked), Route("/corrupt", corrupt)])
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}"


@pytest.fixture
def fake_model(monkeypatch, tmp_path, server):
    monkeypatch.setattr(dl, "MODEL_SIZE", len(PAYLOAD))
    monkeypatch.setattr(dl, "MODEL_SHA256", hashlib.sha256(PAYLOAD).hexdigest())
    monkeypatch.setattr(dl, "browser_download_locations", lambda: [tmp_path / "Downloads" / dl.MODEL_FILE])
    monkeypatch.setattr(dl, "_system_proxy", lambda: None)
    HITS.clear()
    return tmp_path


def run(coro):
    return asyncio.run(coro)


def test_falls_back_to_next_source_and_verifies(fake_model, server, monkeypatch):
    monkeypatch.setattr(dl, "URLS", [f"{server}/blocked", f"{server}/good"])
    target = fake_model / "model" / dl.MODEL_FILE
    seen = []
    out = run(dl.obtain_model(target, lambda d, ph: seen.append(ph)))
    assert out.read_bytes() == PAYLOAD and "verifying" in seen
    assert [h[0] for h in HITS] == ["blocked", "good"]


def test_resumes_partial_download(fake_model, server, monkeypatch):
    monkeypatch.setattr(dl, "URLS", [f"{server}/good"])
    target = fake_model / "m" / dl.MODEL_FILE
    target.parent.mkdir()
    target.with_suffix(".part").write_bytes(PAYLOAD[:500_000])
    run(dl.obtain_model(target, lambda d, ph: None))
    assert target.read_bytes() == PAYLOAD and HITS[0] == ("good", "bytes=500000-")


def test_corrupt_source_is_rejected_then_next_used(fake_model, server, monkeypatch):
    monkeypatch.setattr(dl, "URLS", [f"{server}/corrupt", f"{server}/good"])
    target = fake_model / "m2" / dl.MODEL_FILE
    run(dl.obtain_model(target, lambda d, ph: None))
    assert target.read_bytes() == PAYLOAD


def test_error_lists_every_reason(fake_model, server, monkeypatch):
    monkeypatch.setattr(dl, "URLS", [f"{server}/blocked", "http://127.0.0.1:9/nothing"])
    with pytest.raises(dl.DownloadError) as e:
        run(dl.obtain_model(fake_model / "m3" / dl.MODEL_FILE, lambda d, ph: None))
    assert "HTTP 403" in str(e.value) and "could not connect" in str(e.value)


def test_uses_browser_download_from_downloads_folder(fake_model, monkeypatch):
    monkeypatch.setattr(dl, "URLS", ["http://127.0.0.1:9/never"])
    dl_dir = fake_model / "Downloads"
    dl_dir.mkdir()
    (dl_dir / dl.MODEL_FILE).write_bytes(PAYLOAD)
    target = fake_model / "m4" / dl.MODEL_FILE
    run(dl.obtain_model(target, lambda d, ph: None))
    assert target.read_bytes() == PAYLOAD and not (dl_dir / dl.MODEL_FILE).exists() and HITS == []


def test_ssl_context_uses_system_store():
    ctx = dl._ssl_context()
    assert ctx is not True  # truststore is installed: the OS certificate store is used


def test_engine_rejects_wrong_chosen_file(fake_model, monkeypatch, tmp_path):
    monkeypatch.setenv("BEP_ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    from bep_assistant import engine as eng
    monkeypatch.setattr(eng, "verified", dl.verified)
    bad = tmp_path / "other.gguf"
    bad.write_bytes(b"nope")

    async def go():
        e = eng.Engine()
        await e.use_file(bad)
        return e
    e = run(go())
    assert e.status == "error" and "not the correct" in e.error


def test_engine_picks_up_browser_download_automatically(fake_model, monkeypatch, tmp_path):
    """After a blocked download, a file appearing in Downloads is used without pressing Retry."""
    monkeypatch.setenv("BEP_ASSISTANT_DATA_DIR", str(tmp_path / "data2"))
    from bep_assistant import engine as eng
    monkeypatch.setattr(eng, "MODEL_SIZE", len(PAYLOAD))
    monkeypatch.setattr(eng, "browser_download_locations", dl.browser_download_locations)
    monkeypatch.setattr(eng, "AUTO_CHECK_S", 0.2)
    monkeypatch.setattr(dl, "URLS", ["http://127.0.0.1:9/blocked"])

    async def blocked_too(url, part, progress):   # Windows' own networking (only tried on Windows) is blocked too
        raise dl.DownloadError("blocked")
    monkeypatch.setattr(dl, "_powershell_download", blocked_too)
    started = []

    async def fake_start_server(self, model):
        started.append(model)
        self.status = "ready"
        self.ready.set()
    monkeypatch.setattr(eng.Engine, "_start_server", fake_start_server)

    async def go():
        e = eng.Engine()
        e.start()
        for _ in range(100):
            await asyncio.sleep(0.1)
            if e.status == "error":
                break
        assert e.status == "error" and "Could not download" in e.error
        d = fake_model / "Downloads"
        d.mkdir(exist_ok=True)
        (d / dl.MODEL_FILE).write_bytes(PAYLOAD)   # the user's browser download finishes
        await asyncio.wait_for(e.ready.wait(), 10)
        return e
    e = run(go())
    assert e.status == "ready" and started and started[0].read_bytes() == PAYLOAD
