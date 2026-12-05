import json
import socket
import time

import pytest
from starlette.testclient import TestClient

import fake_llm


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def llm_port():
    p = free_port()
    fake_llm.start(p)
    return p


@pytest.fixture
def env(tmp_path, monkeypatch, llm_port):
    monkeypatch.setenv("BEP_ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BEP_ASSISTANT_ENGINE_URL", f"http://127.0.0.1:{llm_port}/v1")
    monkeypatch.setenv("BEP_ASSISTANT_NO_OPEN", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


H = {"X-App-Token": "T"}


def client():
    from bep_assistant.web import AppState, build_app
    st = AppState(token="T")
    return st, TestClient(build_app(st), base_url="http://127.0.0.1")


def upload(c, path, name=None):
    return c.post("/api/docs", content=path.read_bytes(), headers={**H, "X-File-Name": name or path.name})


def wait_ready(c, doc_id, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        d = c.get(f"/api/docs/{doc_id}", headers=H).json()
        if d["meta"]["status"] != "analyzing":
            return d
        time.sleep(0.1)
    raise AssertionError("analysis did not finish")


def sse(r):
    return [json.loads(l[5:]) for l in r.text.splitlines() if l.startswith("data:")]


def test_guard(env):
    st, c = client()
    with c:
        assert c.get("/api/state").status_code == 403
        assert c.get("/api/state", headers=H).status_code == 200
        assert c.get("/?t=bad").status_code == 403 and c.get("/?t=T").status_code == 200
        assert TestClient(c.app, base_url="http://evil.test").get("/api/state", headers=H).status_code == 403


def test_full_flow_and_persistence(env, samples):
    st, c = client()
    with c:
        r = upload(c, samples / "sample_bep.pdf", "Riverside BEP.pdf")
        assert r.status_code == 200, r.text
        meta = r.json()
        assert meta["pages"] == 6 and meta["status"] == "analyzing"
        # instant results are there immediately
        a = c.get(f"/api/docs/{meta['id']}", headers=H).json()["analysis"]
        assert a["counts"] == {"must": 18, "do": 3, "dont": 8} and a["quick_facts"]
        done = wait_ready(c, meta["id"])
        assert done["meta"]["status"] == "ready"
        ai = done["analysis"]["ai"]
        assert set(ai) == {"overview", "naming", "deliverables", "roles", "software"}
        assert ai["overview"]["summary"] == "Hospital BEP under ISO 19650 [p.2]. Invented ref."  # bad ref removed
        assert ai["roles"]["roles"][0]["ref"] == "" and ai["roles"]["roles"][1]["ref"] == "p.3"
        assert ai["deliverables"]["milestones"][0]["lod"] == ""
        assert all(s["state"] == "done" for s in done["analysis"]["steps"])
        # every AI request carried excerpts with references and a JSON schema
        js = [q for q in fake_llm.REQUESTS if q.get("response_format")]
        assert len(js) >= 5 and all("[p." in q["messages"][1]["content"] for q in js[-5:])

        ev = sse(c.post(f"/api/docs/{meta['id']}/chat", json={"message": "Can I email models?"}, headers=H))
        assert "".join(e["text"] for e in ev if e["type"] == "text") == fake_llm.CHAT_TEXT
        assert ev[-1]["type"] == "end" and any(e["type"] == "meta" for e in ev)
        prompt = fake_llm.REQUESTS[-1]["messages"][-1]["content"]
        assert "Excerpts:" in prompt and "[p.3]" in prompt and "email" in prompt.lower()
        src = c.get(f"/api/docs/{meta['id']}/source", params={"ref": "p.3"}, headers=H).json()
        assert any("email" in p["text"] for p in src["passages"])
        exp = c.post(f"/api/docs/{meta['id']}/export", json={}, headers=H).json()
        html = open(exp["path"], encoding="utf-8").read()
        assert "Do not use spaces or special characters" in html and "§5.1 p.4" in html

    # restart: the document, its analysis and its chat are still there (no re-analysis)
    n_requests = len(fake_llm.REQUESTS)
    st2, c2 = client()
    with c2:
        docs = c2.get("/api/state", headers=H).json()["docs"]
        assert [d["name"] for d in docs] == ["Riverside BEP.pdf"] and docs[0]["status"] == "ready"
        assert len(c2.get(f"/api/docs/{meta['id']}/chat", headers=H).json()["messages"]) == 2
        time.sleep(0.3)
        assert len(fake_llm.REQUESTS) == n_requests
        # edited title (the name at the top): kept after a restart and a re-add, used in the export; file name unchanged
        r = c2.post(f"/api/docs/{meta['id']}/title", json={"title": "  Riverside   Medical Centre  "}, headers=H)
        assert r.json()["title"] == "Riverside Medical Centre" and r.json()["name"] == "Riverside BEP.pdf"
        assert c2.post(f"/api/docs/{meta['id']}/title", json={"title": "  "}, headers=H).status_code == 400
        assert c2.post("/api/docs/nope/title", json={"title": "x"}, headers=H).status_code == 404
        assert upload(c2, samples / "sample_bep.pdf", "Riverside BEP.pdf").json()["title"] == "Riverside Medical Centre"
    st3, c3 = client()
    with c3:
        assert c3.get(f"/api/docs/{meta['id']}", headers=H).json()["meta"]["title"] == "Riverside Medical Centre"
        exp = c3.post(f"/api/docs/{meta['id']}/export", json={}, headers=H).json()
        assert "Riverside Medical Centre" in open(exp["path"], encoding="utf-8").read()
        c2 = c3
        assert c2.delete(f"/api/docs/{meta['id']}", headers=H).json() == {"deleted": True}
        assert c2.get("/api/state", headers=H).json()["docs"] == []


def test_upload_errors_and_duplicates(env, samples, tmp_path):
    st, c = client()
    with c:
        bad = tmp_path / "scan.pdf"
        bad.write_bytes(b"%PDF-1.4 broken")
        r = upload(c, bad)
        assert r.status_code == 422 and "PDF" in r.json()["error"]
        r = c.post("/api/docs", content=b"x", headers={**H, "X-File-Name": "a.exe"})
        assert r.status_code == 422
        a = upload(c, samples / "sample_bep.txt").json()
        b = upload(c, samples / "sample_bep.txt", "renamed.txt").json()
        assert a["id"] == b["id"] and len(c.get("/api/state", headers=H).json()["docs"]) == 1


def test_many_files_at_once_while_ai_is_saving(env, samples, tmp_path):
    """Regression: uploads (threads) and the AI worker saving at the same time used one temp file → HTTP 500."""
    import threading

    st, c = client()
    files = []
    for i in range(12):  # 12 different documents
        f = tmp_path / f"bep_{i}.txt"
        f.write_text((samples / "sample_bep.txt").read_text() + f"\nRevision note {i}: files must be checked.\n")
        files.append(f)
    with c:
        stop = threading.Event()

        def hammer():  # simulate the background worker saving progress continuously
            while not stop.is_set():
                st.library._save()
                st.library.listing()
        t = threading.Thread(target=hammer)
        t.start()
        results = []
        workers = [threading.Thread(target=lambda f=f: results.append(upload(c, f).status_code)) for f in files]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        stop.set()
        t.join()
        assert results == [200] * 12
        docs = c.get("/api/state", headers=H).json()["docs"]
        assert len(docs) == 12
        for d in docs:
            wait_ready(c, d["id"], timeout=60)
        assert all(d["status"] == "ready" for d in c.get("/api/state", headers=H).json()["docs"])
    leftovers = list((tmp_path / "data" / "library").glob("*.tmp"))
    assert leftovers == []


def test_cut_off_ai_answer_is_retried_then_kept_partially_with_reason(env, samples):
    st, c = client()
    with c:
        fake_llm.TRUNCATE["times"] = 1          # first answer cut off -> automatic briefer retry succeeds
        doc = upload(c, samples / "sample_bep.pdf").json()
        d = wait_ready(c, doc["id"])
        assert d["meta"]["status"] == "ready"
        steps = {s["key"]: s for s in d["analysis"]["steps"]}
        assert steps["overview"]["state"] == "done" and not steps["overview"]["reason"]
        retry_prompt = [q for q in fake_llm.REQUESTS if q.get("response_format")][-5]["messages"][1]["content"]
        assert "too long" in retry_prompt  # the retry asked for shorter values

    st, c = client()
    with c:
        fake_llm.TRUNCATE["times"] = 2          # both attempts cut off -> keep the complete items, explain why
        doc = upload(c, samples / "sample_bep.txt").json()
        d = wait_ready(c, doc["id"])
        steps = {s["key"]: s for s in d["analysis"]["steps"]}
        ov = steps["overview"]
        assert ov["state"] == "done" and "list shortened" in ov["detail"] and "longer than" in ov["reason"]
        assert d["analysis"]["ai"]["overview"]["summary"]  # partial data was kept
        fake_llm.TRUNCATE["times"] = 0


def test_repair_json():
    from bep_assistant.llm import repair_json
    assert repair_json('{"roles":[{"r":"a"},{"r":"b"},{"r":"c') == {"roles": [{"r": "a"}, {"r": "b"}]}
    assert repair_json('{"s":"a } b [x]","l":[1,2') == {"s": "a } b [x]", "l": [1]}
    assert repair_json('{"a') is None


def test_fix_reruns_one_card_with_a_bigger_answer_limit(env, samples):
    st, c = client()
    with c:
        fake_llm.TRUNCATE["times"] = 2                       # first card gets cut off twice -> "list shortened"
        doc = upload(c, samples / "sample_bep.pdf").json()
        d = wait_ready(c, doc["id"])
        steps = {s["key"]: s for s in d["analysis"]["steps"]}
        assert "list shortened" in steps["overview"]["detail"] and steps["overview"]["level"] == "standard"
        other_before = d["analysis"]["ai"]["roles"]
        n_before = len(fake_llm.REQUESTS)

        assert c.post(f"/api/docs/{doc['id']}/steps/overview/fix", json={"level": "huge"}, headers=H).status_code == 400
        assert c.post(f"/api/docs/{doc['id']}/steps/nope/fix", json={"level": "long"}, headers=H).status_code == 400
        r = c.post(f"/api/docs/{doc['id']}/steps/overview/fix", json={"level": "long"}, headers=H)
        assert r.status_code == 200
        d = wait_ready(c, doc["id"])
        new = [q for q in fake_llm.REQUESTS[n_before:] if q.get("response_format")]
        assert len(new) == 1                                   # only the fixed card was re-run
        assert new[0]["max_tokens"] == 4096
        facts_schema = new[0]["response_format"]["json_schema"]["schema"]["properties"]["facts"]
        assert facts_schema["maxItems"] == 12                  # 8 items x 1.5
        steps = {s["key"]: s for s in d["analysis"]["steps"]}
        assert steps["overview"]["state"] == "done" and not steps["overview"]["reason"]
        assert steps["overview"]["level"] == "long" and d["analysis"]["levels"]["overview"] == "long"
        assert d["analysis"]["ai"]["roles"] == other_before    # other cards untouched

        c.post(f"/api/docs/{doc['id']}/steps/roles/fix", json={"level": "max"}, headers=H)
        wait_ready(c, doc["id"])
        assert fake_llm.REQUESTS[-1]["max_tokens"] == 5600


def test_colour_theme_is_saved_and_applied_before_the_page_draws(env):
    st, c = client()
    with c:
        assert c.get("/api/state", headers=H).json()["palette"] == "crimson"     # default
        assert 'data-palette="crimson"' in c.get("/?t=T").text
        assert c.post("/api/settings/palette", json={"palette": "ocean"}, headers=H).json() == {"palette": "ocean"}
        assert c.post("/api/settings/palette", json={"palette": "neon"}, headers=H).status_code == 400
        assert c.post("/api/settings/palette", json={"palette": "forest"}).status_code in (401, 403)   # token needed
    st2, c2 = client()                                                           # next app start
    with c2:
        assert c2.get("/api/state", headers=H).json()["palette"] == "ocean"
        assert 'data-palette="ocean"' in c2.get("/?t=T").text


def test_chat_width_is_remembered_and_kept_within_limits(env):
    st, c = client()
    with c:
        assert "--chat-w" not in c.get("/?t=T").text                                  # default width
        assert c.post("/api/settings/chat-width", json={"width": 520}, headers=H).json() == {"width": 520}
        assert c.post("/api/settings/chat-width", json={"width": "wide"}, headers=H).status_code == 400
    st2, c2 = client()
    with c2:
        assert 'style="--chat-w:520px"' in c2.get("/?t=T").text                       # next start
        assert c2.post("/api/settings/chat-width", json={"width": 5000}, headers=H).json() == {"width": 900}
        assert c2.post("/api/settings/chat-width", json={"width": None}, headers=H).json() == {"width": None}
        assert "--chat-w" not in c2.get("/?t=T").text                                 # reset
        c2.post("/api/settings/palette", json={"palette": "forest"}, headers=H)
        assert 'data-palette="forest"' in c2.get("/?t=T").text                         # settings kept apart
