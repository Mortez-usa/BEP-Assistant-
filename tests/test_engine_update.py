"""Upgrading from the previous model: keep working on it, fetch the new one in the background,
switch over when no answer is being written, then delete the old file."""
import asyncio
import hashlib

import pytest

from bep_assistant import downloader as dl
from bep_assistant import llm

NEW = bytes(range(256)) * 4096          # 1 MiB stand-in for the new model
OLD = b"old-model" * 1000               # stand-in for the previous model (1.1.x)
OLDER = b"older-model" * 900            # stand-in for the model before that (1.0.x)
LEGACY = dl.LEGACY_MODELS[0][0]
OLDEST = dl.LEGACY_MODELS[1][0]


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("BEP_ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("BEP_ASSISTANT_ENGINE_URL", raising=False)
    from bep_assistant import engine as eng
    from bep_assistant.paths import sub
    for mod in (dl, eng):
        monkeypatch.setattr(mod, "MODEL_SIZE", len(NEW))
        monkeypatch.setattr(mod, "LEGACY_MODELS", [(LEGACY, len(OLD)), (OLDEST, len(OLDER))])
    monkeypatch.setattr(dl, "MODEL_SHA256", hashlib.sha256(NEW).hexdigest())
    monkeypatch.setattr(eng, "browser_download_locations", lambda: [tmp_path / "Downloads" / dl.MODEL_FILE])
    monkeypatch.setattr(eng, "AUTO_CHECK_S", 0.1)
    monkeypatch.setattr(eng, "AUTO_RETRY_S", 0.3)
    legacy = sub("model") / LEGACY
    legacy.write_bytes(OLD)
    started = []

    async def fake_start_server(self, model):
        started.append(model.name)
        self.status = "ready"
        self.ready.set()
    monkeypatch.setattr(eng.Engine, "_start_server", fake_start_server)
    monkeypatch.setattr(eng.Engine, "stop", lambda self: (self.ready.clear(), setattr(self, "status", "idle")))
    return eng, legacy, started, tmp_path


def run(coro):
    return asyncio.run(coro)


def test_keeps_working_on_old_model_then_switches_and_cleans_up(env, monkeypatch):
    eng, legacy, started, _ = env
    gate = asyncio.Event

    async def go():
        release = gate()

        async def slow_download(target, progress):
            progress(len(NEW) // 2, "downloading")
            await release.wait()
            target.write_bytes(NEW)
            return target
        monkeypatch.setattr(eng, "obtain_model", slow_download)
        e = eng.Engine()
        e.start()
        await asyncio.wait_for(e.ready.wait(), 5)
        # usable at once, on the previous model, with the update reported
        assert started == [LEGACY] and e.status == "ready"
        await asyncio.sleep(0.1)
        st = e.state()["update"]
        assert st["status"] == "download" and st["progress"] == 50
        # an answer is being written when the download completes: the switch must wait for it
        llm.ACTIVE += 1
        release.set()
        await asyncio.sleep(0.6)
        assert e.state()["update"]["status"] == "installing" and started == [LEGACY]
        assert not e.ready.is_set()        # new requests wait meanwhile
        llm.ACTIVE -= 1
        for _ in range(100):
            await asyncio.sleep(0.05)
            if e.update is None:
                break
        return e
    e = run(go())
    assert started == [LEGACY, dl.MODEL_FILE]
    assert e.update is None and e.status == "ready" and e.ready.is_set()
    assert not legacy.exists()             # disk space freed


def test_blocked_update_keeps_old_model_and_retry_works(env, monkeypatch):
    eng, legacy, started, _ = env
    calls = []

    async def failing(target, progress):
        calls.append(1)
        if len(calls) < 2:
            raise dl.DownloadError("blocked by proxy")
        target.write_bytes(NEW)
        return target
    monkeypatch.setattr(eng, "obtain_model", failing)
    monkeypatch.setattr(eng, "AUTO_RETRY_S", 60)   # only the Retry button should trigger the 2nd try

    async def go():
        e = eng.Engine()
        e.start()
        await asyncio.wait_for(e.ready.wait(), 5)
        for _ in range(50):
            await asyncio.sleep(0.05)
            if (e.update or {}).get("status") == "error":
                break
        assert e.update["status"] == "error" and "blocked by proxy" in e.update["error"]
        assert e.status == "ready" and legacy.exists()     # still working on the old model
        e.start()                                           # the Retry button
        for _ in range(100):
            await asyncio.sleep(0.05)
            if e.update is None:
                break
        return e
    e = run(go())
    assert len(calls) == 2 and started == [LEGACY, dl.MODEL_FILE] and not legacy.exists()


def test_new_model_that_fails_to_start_falls_back(env, monkeypatch):
    eng, legacy, started, _ = env

    async def instant(target, progress):
        target.write_bytes(NEW)
        return target
    monkeypatch.setattr(eng, "obtain_model", instant)

    async def picky_start(self, model):
        started.append(model.name)
        if model.name == dl.MODEL_FILE:
            raise RuntimeError("engine exited")
        self.status = "ready"
        self.ready.set()
    monkeypatch.setattr(eng.Engine, "_start_server", picky_start)

    async def go():
        e = eng.Engine()
        e.start()
        for _ in range(100):
            await asyncio.sleep(0.05)
            if (e.update or {}).get("status") == "failed":
                break
        return e
    e = run(go())
    assert e.update["status"] == "failed" and e.status == "ready" and e.ready.is_set()
    assert started == [LEGACY, dl.MODEL_FILE, LEGACY] and legacy.exists()


def test_fresh_install_downloads_new_model_directly(env, monkeypatch):
    eng, legacy, started, _ = env
    legacy.unlink()

    async def instant(target, progress):
        target.write_bytes(NEW)
        return target
    monkeypatch.setattr(eng, "obtain_model", instant)

    async def go():
        e = eng.Engine()
        e.start()
        await asyncio.wait_for(e.ready.wait(), 5)
        return e
    e = run(go())
    assert started == [dl.MODEL_FILE] and e.update is None


def test_upgrade_from_the_oldest_model_too_and_both_are_cleaned_up(env, monkeypatch):
    eng, legacy, started, _ = env
    from bep_assistant.paths import sub
    legacy.unlink()
    oldest = sub("model") / OLDEST
    oldest.write_bytes(OLDER)

    async def instant(target, progress):
        target.write_bytes(NEW)
        return target
    monkeypatch.setattr(eng, "obtain_model", instant)

    async def go():
        e = eng.Engine()
        e.start()
        for _ in range(100):
            await asyncio.sleep(0.05)
            if len(started) == 2 and e.update is None:
                break
        return e
    e = run(go())
    assert started == [OLDEST, dl.MODEL_FILE] and not oldest.exists() and e.update is None


def test_clear_message_when_the_drive_is_too_full(monkeypatch, tmp_path):
    import collections
    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(dl.shutil, "disk_usage", lambda p: usage(100e9, 95e9, 5e9))
    monkeypatch.setattr(dl, "browser_download_locations", lambda: [])
    with pytest.raises(dl.DownloadError, match="not enough free disk space"):
        run(dl.obtain_model(tmp_path / "m" / dl.MODEL_FILE, lambda *a: None))


def test_thread_counts_are_sane():
    from bep_assistant.engine import cpu_threads
    t, tb = cpu_threads()
    assert 1 <= t <= tb


def test_requests_never_ask_the_model_to_think(monkeypatch):
    sent = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '{"a": 1}'}, "finish_reason": "stop"}], "usage": {}}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json):
            sent.append(json)
            return FakeResp()
    monkeypatch.setattr(llm.httpx, "AsyncClient", FakeClient)
    out = run(llm.json_completion("http://x/v1", "s", "u", {"type": "object"}))
    assert out == {"a": 1} and sent[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert llm.ACTIVE == 0


def test_naming_fields_are_lined_up_with_the_documents_pattern():
    from bep_assistant.library import align_naming
    shifted = {"found": True, "pattern": "Project-Originator-Volume-Level-Type-Role-Number",
               "example": "RMC-NOR-ZZ-03-M3-A-0001.rvt", "ref": "p.4",
               "fields": [{"field": "Project", "meaning": "Project code (e.g., RMC)"},
                          {"field": "Volume", "meaning": "Level number (e.g., 03)"}]}   # skipped/shifted
    out = align_naming(shifted)
    assert [f["field"] for f in out["fields"]] == ["Project", "Originator", "Volume", "Level", "Type", "Role", "Number"]
    assert out["fields"][2]["meaning"].endswith("(e.g., ZZ)") and out["fields"][3]["meaning"].endswith("(e.g., 03)")
    assert "Level number" not in out["fields"][2]["meaning"]
    aligned = {"found": True, "pattern": "Proj_Zone_No", "example": "P1_Z2_007.dwg",
               "fields": [{"field": "Proj", "meaning": "Job number"}, {"field": "Zone", "meaning": "Area"},
                          {"field": "No", "meaning": "Counter"}]}
    assert [f["meaning"] for f in align_naming(aligned)["fields"]] == ["Job number (e.g., P1)", "Area (e.g., Z2)", "Counter (e.g., 007)"]
    odd = {"found": True, "pattern": "A-B-C", "example": "x-y", "fields": [{"field": "A", "meaning": "m"}]}
    assert align_naming(odd) == odd          # example does not match the pattern: left as the AI wrote it
