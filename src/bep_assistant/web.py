"""Local API + UI on 127.0.0.1, guarded by a per-launch token (same model as AutoCAD AI)."""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import os
import secrets
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import unquote

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from . import __version__, chat
from .engine import Engine
from .extract import SUPPORTED, ExtractError
from .library import Library
from .updater import Updater
from .paths import data_dir, exports_dir, package_dir

log = logging.getLogger(__name__)
UI_DIR = package_dir() / "ui"
MAX_UPLOAD = 300 * 1024 * 1024


class AppState:
    def __init__(self, token: str | None = None):
        self.token = token or secrets.token_urlsafe(24)
        self.engine = Engine()
        self.library = Library()
        self.on_quit = None
        self.chat_locks: dict[str, asyncio.Lock] = {}
        self.updater = Updater()


PALETTES = ("crimson", "ocean", "forest", "amethyst")


def _settings_file():
    return data_dir() / "settings.json"


CHAT_WIDTH = (300, 900)   # the chat panel can be dragged between these widths (pixels)


def _load_settings() -> dict:
    try:
        data = json.loads(_settings_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_palette() -> str:
    name = _load_settings().get("palette")
    return name if name in PALETTES else PALETTES[0]


def load_chat_width() -> int | None:
    w = _load_settings().get("chat_width")
    return int(w) if isinstance(w, (int, float)) and CHAT_WIDTH[0] <= w <= CHAT_WIDTH[1] else None


def save_palette(name: str) -> None:
    _save_setting("palette", name)


def _save_setting(key: str, value) -> None:
    data = _load_settings()
    data[key] = value
    tmp = _settings_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(_settings_file())


def _j(data, status=200):
    return JSONResponse(data, status_code=status)


def build_app(state: AppState):
    lib, engine = state.library, state.engine

    async def index(request: Request):
        if request.query_params.get("t") != state.token:
            return Response("Open BEP Assistant from its shortcut.", status_code=403)
        # the chosen colour theme is applied before the page is drawn (no flash of the default colours)
        page = (UI_DIR / "index.html").read_text(encoding="utf-8")
        width = load_chat_width()
        style = f' style="--chat-w:{width}px"' if width else ""
        page = page.replace('<html lang="en">', f'<html lang="en" data-palette="{load_palette()}"{style}>', 1)
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    async def static(request: Request):
        path = (UI_DIR / request.path_params["name"]).resolve()
        if path.parent != UI_DIR.resolve() or not path.is_file():
            return Response(status_code=404)
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    async def get_state(request: Request):
        return _j({"version": __version__, "engine": engine.state(), "docs": lib.listing(),
                   "supported": sorted(SUPPORTED), "can_quit": state.on_quit is not None,
                   "update": state.updater.state(), "palette": load_palette(), "palettes": list(PALETTES)})

    async def set_palette(request: Request):
        try:
            name = (await request.json()).get("palette")
        except ValueError:
            name = None
        if name not in PALETTES:
            return _j({"error": "unknown theme"}, 400)
        await asyncio.to_thread(save_palette, name)
        return _j({"palette": name})

    async def set_chat_width(request: Request):
        try:
            width = (await request.json()).get("width", "missing")
        except ValueError:
            width = "missing"
        if width is None:                                   # double-click on the edge: back to the default
            await asyncio.to_thread(_save_setting, "chat_width", None)
            return _j({"width": None})
        if not isinstance(width, (int, float)) or isinstance(width, bool):
            return _j({"error": "width needed"}, 400)
        width = int(min(max(width, CHAT_WIDTH[0]), CHAT_WIDTH[1]))
        await asyncio.to_thread(_save_setting, "chat_width", width)
        return _j({"width": width})

    async def upload(request: Request):
        name = unquote(request.headers.get("x-file-name", "")).strip()
        if not name:
            return _j({"error": "missing file name"}, 400)
        if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
            return _j({"error": "This file is larger than 300 MB."}, 413)
        data = await request.body()
        if not data:
            return _j({"error": "The file is empty."}, 400)
        try:
            meta = await asyncio.to_thread(lib.add, name, data)
        except ExtractError as exc:
            return _j({"error": str(exc)}, 422)
        return _j(meta)

    async def get_doc(request: Request):
        doc_id = request.path_params["id"]
        meta = lib.docs.get(doc_id)
        if not meta:
            return _j({"error": "not found"}, 404)
        return _j({"meta": meta, "analysis": lib.analysis(doc_id)})

    async def delete_doc(request: Request):
        ok = lib.delete(request.path_params["id"])
        return _j({"deleted": ok}, 200 if ok else 404)

    async def set_title(request: Request):
        try:
            body = await request.json()
            meta = lib.set_title(request.path_params["id"], str(body.get("title", "")))
        except ValueError as exc:
            return _j({"error": str(exc) if "empty" in str(exc) else "invalid request"}, 400)
        return _j(meta) if meta else _j({"error": "not found"}, 404)

    async def retry_doc(request: Request):
        lib.retry(request.path_params["id"])
        return _j({"ok": True})

    async def fix_step(request: Request):
        body = await request.json()
        try:
            lib.fix_step(request.path_params["id"], request.path_params["key"], body.get("level", "long"))
        except KeyError:
            return _j({"error": "not found"}, 404)
        except ValueError as exc:
            return _j({"error": str(exc)}, 400)
        return _j({"ok": True})

    async def source(request: Request):
        doc_id = request.path_params["id"]
        if doc_id not in lib.docs:
            return _j({"error": "not found"}, 404)
        ref = request.query_params.get("ref", "")
        idx = await asyncio.to_thread(lib.index, doc_id)
        chunks = idx.by_ref(ref)
        if not chunks and ref.startswith("§"):
            num = ref[1:]
            chunks = [c for c in idx.chunks if c.section.split(" ", 1)[0] == num]
        return _j({"ref": ref, "passages": [{"text": c.text, "section": c.section} for c in chunks[:6]]})

    async def open_original(request: Request):
        p = lib.original_file(request.path_params["id"])
        if not p or not p.exists():
            return _j({"error": "not found"}, 404)
        _open_path(p)
        return _j({"ok": True})

    async def get_chat(request: Request):
        doc_id = request.path_params["id"]
        return _j({"messages": chat.load_history(lib.chat_path(doc_id))})

    async def reset_chat(request: Request):
        lib.chat_path(request.path_params["id"]).unlink(missing_ok=True)
        return _j({"ok": True})

    async def post_chat(request: Request):
        doc_id = request.path_params["id"]
        meta = lib.docs.get(doc_id)
        if not meta:
            return _j({"error": "not found"}, 404)
        question = ((await request.json()).get("message") or "").strip()
        if not question:
            return _j({"error": "empty question"}, 400)
        lock = state.chat_locks.setdefault(doc_id, asyncio.Lock())
        if lock.locked():
            return _j({"error": "Still answering the previous question."}, 409)

        async def events():
            async with lock:
                path = lib.chat_path(doc_id)
                history = chat.load_history(path)
                text = ""
                try:
                    if not engine.ready.is_set():
                        yield _sse({"type": "status", "message": "The offline AI is still getting ready…"})
                        await engine.ready.wait()
                    idx = await asyncio.to_thread(lib.index, doc_id)
                    async for ev in chat.answer(engine.url(), meta["name"], question, idx,
                                                lib.analysis(doc_id), history):
                        if ev["type"] == "text":
                            text += ev["text"]
                        yield _sse(ev)
                    history += [{"role": "user", "content": question, "t": time.time()},
                                {"role": "assistant", "content": text.strip(), "t": time.time()}]
                    chat.save_history(path, history)
                except Exception as exc:
                    log.exception("chat failed")
                    yield _sse({"type": "error", "message": str(exc) or type(exc).__name__})
                finally:
                    yield _sse({"type": "end"})

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    async def export(request: Request):
        doc_id = request.path_params["id"]
        meta = lib.docs.get(doc_id)
        if not meta:
            return _j({"error": "not found"}, 404)
        path = await asyncio.to_thread(write_checklist, meta, lib.analysis(doc_id))
        _open_path(path)
        return _j({"path": str(path)})

    async def engine_retry(request: Request):
        engine.start()
        return _j(engine.state())

    async def engine_browser(request: Request):
        """Open the model download in the user's browser (it already works with the company proxy)."""
        if not os.environ.get("BEP_ASSISTANT_NO_OPEN"):
            webbrowser.open(engine.state()["browser_url"])
        return _j({"ok": True})

    async def engine_choose(request: Request):
        """Native 'open file' dialog for a model file the user already has."""
        path = None
        body = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
        if body.get("path"):  # tests / browser mode: path given directly
            path = body["path"]
        else:
            try:
                import webview
                win = webview.windows[0] if webview.windows else None
                if win is None:
                    return _j({"error": "File dialog is not available in browser mode."}, 400)
                res = await asyncio.to_thread(win.create_file_dialog, webview.OPEN_DIALOG,
                                              file_types=("AI model (*.gguf)",))
                path = res[0] if res else None
            except Exception as exc:
                return _j({"error": f"File dialog failed: {exc}"}, 500)
        if not path:
            return _j({"cancelled": True})
        asyncio.create_task(engine.use_file(Path(path)))
        return _j({"ok": True})

    async def update_check(request: Request):
        return _j(await state.updater.check())

    async def update_seen(request: Request):
        state.updater.mark_seen()
        return _j(state.updater.state())

    async def update_page(request: Request):
        if not os.environ.get("BEP_ASSISTANT_NO_OPEN"):
            webbrowser.open(state.updater.state()["page"])
        return _j({"ok": True})

    async def quit_app(request: Request):
        if state.on_quit:
            asyncio.get_running_loop().call_later(0.3, state.on_quit)
        return _j({"ok": True})

    @contextlib.asynccontextmanager
    async def lifespan(app):
        engine.start()
        lib.start(engine)
        if not os.environ.get("BEP_ASSISTANT_NO_UPDATE_CHECK"):
            state.updater.start_auto()
        yield
        if lib.worker:
            lib.worker.cancel()
        await asyncio.to_thread(engine.stop)

    routes = [
        Route("/", index), Route("/ui/{name}", static),
        Route("/api/state", get_state),
        Route("/api/docs", upload, methods=["POST"]),
        Route("/api/docs/{id}", get_doc), Route("/api/docs/{id}", delete_doc, methods=["DELETE"]),
        Route("/api/docs/{id}/retry", retry_doc, methods=["POST"]),
        Route("/api/docs/{id}/title", set_title, methods=["POST"]),
        Route("/api/docs/{id}/steps/{key}/fix", fix_step, methods=["POST"]),
        Route("/api/docs/{id}/source", source),
        Route("/api/docs/{id}/open", open_original, methods=["POST"]),
        Route("/api/docs/{id}/chat", get_chat), Route("/api/docs/{id}/chat", post_chat, methods=["POST"]),
        Route("/api/docs/{id}/chat/reset", reset_chat, methods=["POST"]),
        Route("/api/docs/{id}/export", export, methods=["POST"]),
        Route("/api/engine/retry", engine_retry, methods=["POST"]),
        Route("/api/engine/browser", engine_browser, methods=["POST"]),
        Route("/api/engine/choose", engine_choose, methods=["POST"]),
        Route("/api/update/check", update_check, methods=["POST"]),
        Route("/api/update/seen", update_seen, methods=["POST"]),
        Route("/api/update/page", update_page, methods=["POST"]),
        Route("/api/quit", quit_app, methods=["POST"]),
        Route("/api/settings/palette", set_palette, methods=["POST"]),
        Route("/api/settings/chat-width", set_chat_width, methods=["POST"]),
    ]
    return Guard(Starlette(routes=routes, lifespan=lifespan), state)


class Guard:
    def __init__(self, app, state: AppState):
        self.app, self.state = app, state

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
            host = headers.get("host", "").rsplit(":", 1)[0].strip("[]")
            if host not in ("127.0.0.1", "localhost"):
                return await Response("forbidden host", status_code=403)(scope, receive, send)
            if scope["path"].startswith("/api/") and not secrets.compare_digest(
                    headers.get("x-app-token", ""), self.state.token):
                return await Response("forbidden", status_code=403)(scope, receive, send)
        return await self.app(scope, receive, send)


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


def _open_path(path) -> None:
    if os.environ.get("BEP_ASSISTANT_NO_OPEN"):
        return
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # noqa: S606
        else:
            webbrowser.open(path.as_uri())
    except Exception:
        log.exception("could not open %s", path)


KIND_LABEL = {"must": ("Must", "#c8102e"), "do": ("Do", "#1f9d55"), "dont": ("Don't", "#9a6100")}


def write_checklist(meta: dict, analysis: dict):
    """A printable HTML checklist (Ctrl+P → PDF) of every Must / Do / Don't with references."""
    ov = (analysis.get("ai") or {}).get("overview") or {}
    title = meta.get("title") or ov.get("title") or analysis.get("title_guess") or meta["name"]
    rules = analysis.get("rules", [])
    e = html.escape
    sections = []
    for kind in ("must", "do", "dont"):
        items = [r for r in rules if r["kind"] == kind]
        if not items:
            continue
        label, color = KIND_LABEL[kind]
        rows = "".join(
            f"<tr><td class=b>☐</td><td>{e(r['text'])}</td><td class=w>{e(', '.join(r['disciplines']))}</td>"
            f"<td class=r>{e(r['ref'])}</td></tr>" for r in items)
        sections.append(f"<h2 style='color:{color}'>{label} <small>({len(items)})</small></h2>"
                        f"<table><tr><th></th><th>Requirement</th><th>Applies to</th><th>Source</th></tr>{rows}</table>")
    doc = f"""<!doctype html><html><head><meta charset=utf-8><title>{e(title)} – checklist</title><style>
body{{font:13px/1.45 'Segoe UI',system-ui,Arial,sans-serif;color:#1c2128;max-width:960px;margin:32px auto;padding:0 24px}}
h1{{font-size:22px;margin:0}} .sub{{color:#5f6b7a;margin:4px 0 20px}} h2{{font-size:16px;margin:24px 0 8px}}
h2 small{{color:#5f6b7a;font-weight:400}} table{{width:100%;border-collapse:collapse}}
th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #dde1e7;vertical-align:top}}
th{{font-size:11px;text-transform:uppercase;color:#5f6b7a}} .b{{width:18px;font-size:15px}} .w{{width:130px;color:#5f6b7a}}
.r{{width:90px;white-space:nowrap;color:#5f6b7a}} @media print{{body{{margin:0}} tr{{break-inside:avoid}}}}
</style></head><body><h1>{e(title)}</h1>
<div class=sub>Checklist of requirements from {e(meta['name'])} · generated by BEP Assistant on {time.strftime('%d %b %Y')}</div>
{''.join(sections) or '<p>No rules were found in this document.</p>'}</body></html>"""
    safe = "".join(ch for ch in os.path.splitext(meta["name"])[0] if ch.isalnum() or ch in " -_.")[:80].strip()
    path = exports_dir() / f"{safe or 'BEP'} - checklist.html"
    path.write_text(doc, encoding="utf-8")
    return path
