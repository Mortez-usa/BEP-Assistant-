"""Document library: files stay until the user deletes them. Analysis results are cached on disk.

Analysis has two phases:
  1. instant (no AI, ~1 s): text extraction, Must/Do/Don't rules, quick facts, naming examples
  2. AI (background, card by card): summary + key facts, naming convention, milestones & deliverables,
     roles, software & formats. Each AI step reads only the relevant excerpts (BM25 retrieval).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import llm
from .extract import ExtractError, Extracted, extract
from .paths import sub
from .retrieval import Index, context_block, make_chunks
from .rules import find_rules, naming_examples, quick_facts, summarize_counts

log = logging.getLogger(__name__)
SCHEMA_VERSION = 1

ANALYSIS_SYSTEM = (
    "You extract information from a BIM Execution Plan (BEP). Use ONLY the excerpts provided. "
    "Each excerpt starts with its reference in square brackets, e.g. [p.12] or [§5.1]; copy that reference "
    "into the 'ref' fields. If something is not in the excerpts, leave the field empty or the list empty. "
    "Never invent names, dates, numbers or software versions. Keep every value short: at most 15 words. "
    "If there are many items, list the most important ones first."
)

S = {"type": "string"}


def _arr(props: dict, required: list[str], max_items: int = 15) -> dict:
    return {"type": "array", "maxItems": max_items,
            "items": {"type": "object", "properties": props, "required": required}}


AI_TASKS = [
    {
        "key": "overview", "label": "Summary & key facts",
        "query": "project name client employer appointing party lead appointed party purpose scope building "
                 "standard ISO 19650 introduction overview",
        "lead_chunks": 3,
        "prompt": "Write a summary of this BEP for project members (3-5 sentences, plain language, put the "
                  "reference like [p.3] after the facts it uses). Also give the document title as written on its "
                  "cover or first page, the project name, "
                  "client/appointing party, lead appointed party, and up to 6 other key facts (label/value).",
        "schema": {"type": "object", "properties": {
            "title": S, "project": S, "client": S, "lead_party": S, "summary": S,
            "facts": _arr({"label": S, "value": S, "ref": S}, ["label", "value", "ref"], 8)},
            "required": ["title", "project", "client", "lead_party", "summary", "facts"]},
    },
    {
        "key": "naming", "label": "Naming convention",
        "query": "file naming convention name field originator volume zone level location type role number "
                 "suffix status revision example",
        "prompt": "Describe the file naming convention: the pattern (fields joined by their separator), each "
                  "field code/name with its meaning, and one example file name exactly as written. "
                  "If the excerpts contain no naming convention, set found to false.",
        "schema": {"type": "object", "properties": {
            "found": {"type": "boolean"}, "pattern": S, "example": S, "ref": S,
            "fields": _arr({"field": S, "meaning": S}, ["field", "meaning"], 12)},
            "required": ["found", "pattern", "example", "ref", "fields"]},
    },
    {
        "key": "deliverables", "label": "Milestones, deliverables & LOD",
        "query": "stage milestone deliverable deliverables LOD level of detail development LOIN information "
                 "exchange submission handover COBie IFC issue date",
        "prompt": "List the project stages/milestones (name, short description, required LOD/LOIN, date if "
                  "given) and the information deliverables (name, format, when).",
        "schema": {"type": "object", "properties": {
            "milestones": _arr({"name": S, "description": S, "lod": S, "date": S, "ref": S},
                               ["name", "description", "lod", "date", "ref"], 10),
            "deliverables": _arr({"name": S, "format": S, "when": S, "ref": S}, ["name", "format", "when", "ref"], 15)},
            "required": ["milestones", "deliverables"]},
    },
    {
        "key": "roles", "label": "Roles & responsibilities",
        "query": "roles responsibilities responsible BIM manager coordinator information manager task team "
                 "leader appointed party contact",
        "prompt": "List the roles defined in the BEP: role title, person or organisation (if named), and their "
                  "main responsibility in a few words.",
        "schema": {"type": "object", "properties": {
            "roles": _arr({"role": S, "who": S, "responsibility": S, "ref": S},
                          ["role", "who", "responsibility", "ref"], 20)}, "required": ["roles"]},
    },
    {
        "key": "software", "label": "Software, formats & CDE",
        "query": "software version Revit Navisworks ArchiCAD Tekla Civil 3D Solibri IFC file format exchange "
                 "CDE common data environment platform",
        "prompt": "List the software, file formats and CDE/platforms the BEP requires: what it is used for, "
                  "the name, and the version if stated.",
        "schema": {"type": "object", "properties": {
            "items": _arr({"use": S, "name": S, "version": S, "ref": S}, ["use", "name", "version", "ref"], 20)},
            "required": ["items"]},
    },
]


# Answer-length levels the user can pick with "Fix". Each engine slot has 8192 tokens of context
# (prompt ~2000 + answer), so 5600 is the largest answer that still fits safely.
LEVELS = {
    "standard": {"max_tokens": 2048, "items": 1.0, "label": "Standard"},
    "long":     {"max_tokens": 4096, "items": 1.5, "label": "Longer"},
    "max":      {"max_tokens": 5600, "items": 2.0, "label": "Maximum"},
}


def scaled_schema(schema, factor: float):
    """Copy of a JSON schema with every maxItems multiplied (more list items at higher levels)."""
    if isinstance(schema, dict):
        return {k: (int(round(v * factor)) if k == "maxItems" else scaled_schema(v, factor)) for k, v in schema.items()}
    if isinstance(schema, list):
        return [scaled_schema(v, factor) for v in schema]
    return schema


def _doc_id(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


class Library:
    def __init__(self):
        self.index_file = sub("library") / "library.json"
        self.docs: dict[str, dict] = {}
        self._extracted: dict[str, Extracted] = {}
        self._indexes: dict[str, Index] = {}
        self.queue: asyncio.Queue | None = None
        self.worker: asyncio.Task | None = None
        self.engine = None
        self._lock = threading.RLock()
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        try:
            items = json.loads(self.index_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            items = []
        for meta in items:
            self.docs[meta["id"]] = meta

    def _save(self) -> None:
        # Called from the AI worker (event loop) and from uploads (worker threads) at the same time:
        # serialize writers and give every write its own temporary file.
        with self._lock:
            data = json.dumps(list(self.docs.values()), indent=1)
            _atomic_write(self.index_file, data)

    def _analysis_path(self, doc_id: str) -> Path:
        return sub("library") / f"{doc_id}.analysis.json"

    def _text_path(self, doc_id: str) -> Path:
        return sub("library") / f"{doc_id}.text.json"

    def _file_path(self, meta: dict) -> Path:
        return sub("library") / f"{meta['id']}{meta['ext']}"

    def chat_path(self, doc_id: str) -> Path:
        return sub("library") / f"{doc_id}.chat.json"

    def analysis(self, doc_id: str) -> dict:
        try:
            return json.loads(self._analysis_path(doc_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write_analysis(self, doc_id: str, a: dict) -> None:
        with self._lock:
            _atomic_write(self._analysis_path(doc_id), json.dumps(a))

    def extracted(self, doc_id: str) -> Extracted:
        if doc_id not in self._extracted:
            self._extracted[doc_id] = Extracted.from_dict(
                json.loads(self._text_path(doc_id).read_text(encoding="utf-8")))
        return self._extracted[doc_id]

    def index(self, doc_id: str) -> Index:
        if doc_id not in self._indexes:
            self._indexes[doc_id] = Index(make_chunks(self.extracted(doc_id)))
        return self._indexes[doc_id]

    # ------------------------------------------------------------------ public API
    def listing(self) -> list[dict]:
        with self._lock:
            return sorted(list(self.docs.values()), key=lambda m: -m["added"])

    def add(self, name: str, data: bytes) -> dict:
        """Phase 1 runs right here (fast); phase 2 is queued for the AI."""
        name = Path(name).name or "document"
        ext = Path(name).suffix.lower()
        doc_id = _doc_id(data)
        if doc_id in self.docs:
            meta = self.docs[doc_id]
            meta["name"] = name
            self._save()
            return meta
        tmp_meta = {"id": doc_id, "ext": ext}
        path = self._file_path(tmp_meta)
        path.write_bytes(data)
        t0 = time.perf_counter()
        try:
            doc = extract(path)
        except ExtractError:
            path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            path.unlink(missing_ok=True)
            raise ExtractError(f"This file could not be read: {exc}") from exc
        t_read = time.perf_counter() - t0
        t1 = time.perf_counter()
        rules = find_rules(doc)
        facts = quick_facts(doc)
        names = naming_examples(doc)
        t_rules = time.perf_counter() - t1
        self._text_path(doc_id).write_text(json.dumps(doc.to_dict()), encoding="utf-8")
        self._extracted[doc_id] = doc
        title = next((b.text for b in doc.blocks[:6] if 10 <= len(b.text) <= 120 and not b.heading), name)
        meta = {"id": doc_id, "name": name, "ext": ext, "kind": doc.kind, "pages": doc.pages,
                "chars": doc.char_count, "added": time.time(), "size": len(data), "status": "analyzing",
                "progress": 0}
        analysis = {
            "version": SCHEMA_VERSION, "title_guess": title,
            "timings": {"read_s": round(t_read, 2), "rules_s": round(t_rules, 2)},
            "rules": [r.to_dict() for r in rules], "counts": summarize_counts(rules),
            "quick_facts": facts, "naming_examples": names,
            "ai": {}, "steps": self._initial_steps(len(doc.blocks), doc.pages, t_read, len(rules), t_rules),
        }
        with self._lock:
            self.docs[doc_id] = meta
            self._write_analysis(doc_id, analysis)
            self._save()
        self.enqueue(doc_id)
        return meta

    @staticmethod
    def _initial_steps(blocks, pages, t_read, nrules, t_rules) -> list[dict]:
        what = f"{pages} pages" if pages else f"{blocks} paragraphs"
        steps = [{"key": "read", "label": "Reading the document", "state": "done", "detail": f"{what} · {t_read:.1f} s"},
                 {"key": "rules", "label": "Finding rules (must / shall / do not…)", "state": "done",
                  "detail": f"{nrules} found · {t_rules:.1f} s"}]
        steps += [{"key": t["key"], "label": "AI: " + t["label"], "state": "todo", "detail": ""} for t in AI_TASKS]
        return steps

    def set_title(self, doc_id: str, title: str) -> dict | None:
        """The name shown at the top of the dashboard; overrides the title the AI found."""
        title = " ".join((title or "").split())[:200]
        if not title:
            raise ValueError("The name cannot be empty.")
        with self._lock:
            meta = self.docs.get(doc_id)
            if not meta:
                return None
            meta["title"] = title
            self._save()
            return meta

    def delete(self, doc_id: str) -> bool:
        with self._lock:
            meta = self.docs.pop(doc_id, None)
        if not meta:
            return False
        for p in (self._file_path(meta), self._text_path(doc_id), self._analysis_path(doc_id), self.chat_path(doc_id)):
            p.unlink(missing_ok=True)
        self._extracted.pop(doc_id, None)
        self._indexes.pop(doc_id, None)
        self._save()
        return True

    def original_file(self, doc_id: str) -> Path | None:
        meta = self.docs.get(doc_id)
        return self._file_path(meta) if meta else None

    # ------------------------------------------------------------------ AI phase
    def start(self, engine) -> None:
        self.engine = engine
        self.queue = asyncio.Queue()
        self.worker = asyncio.create_task(self._work())
        for meta in self.listing()[::-1]:  # resume unfinished analyses (oldest first)
            if meta.get("status") in ("analyzing", "error"):
                self.enqueue(meta["id"])

    def enqueue(self, doc_id: str) -> None:
        if self.queue is not None:
            self.queue.put_nowait(doc_id)

    def retry(self, doc_id: str) -> None:
        meta = self.docs.get(doc_id)
        if meta:
            meta["status"], meta["error"] = "analyzing", None
            a = self.analysis(doc_id)
            for s in a.get("steps", []):
                if s["state"] == "error":
                    s["state"], s["detail"] = "todo", ""
            self._write_analysis(doc_id, a)
            self._save()
            self.enqueue(doc_id)

    def fix_step(self, doc_id: str, key: str, level: str) -> None:
        """Re-run one AI card with a larger answer limit; the other cards are kept."""
        if level not in LEVELS:
            raise ValueError(f"unknown level {level!r}")
        if key not in {t["key"] for t in AI_TASKS}:
            raise ValueError(f"unknown step {key!r}")
        with self._lock:
            meta = self.docs.get(doc_id)
            if not meta:
                raise KeyError(doc_id)
            a = self.analysis(doc_id)
            a.setdefault("ai", {}).pop(key, None)
            a.setdefault("levels", {})[key] = level
            for st in a.get("steps", []):
                if st["key"] == key:
                    st.update(state="todo", detail=f"{LEVELS[level]['label']} answer requested", reason="", level=level)
            self._write_analysis(doc_id, a)
            meta["status"], meta["error"] = "analyzing", None
            self._save()
        self.enqueue(doc_id)

    async def _work(self) -> None:
        while True:
            doc_id = await self.queue.get()
            try:
                if doc_id in self.docs and self.docs[doc_id].get("status") != "ready":
                    await self.engine.ready.wait()
                    await self._analyze(doc_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("analysis failed")

    async def _analyze(self, doc_id: str) -> None:
        meta = self.docs[doc_id]
        a = self.analysis(doc_id)
        idx = self.index(doc_id)
        valid_refs = {c.ref for c in idx.chunks}
        todo = [t for t in AI_TASKS if t["key"] not in a.get("ai", {})]
        t0 = time.perf_counter()
        errors = 0
        for n, task in enumerate(todo):
            if doc_id not in self.docs:
                return
            await self.engine.ready.wait()   # the engine may restart between steps (model update)
            self._set_step(a, task["key"], "run", "reading…")
            meta["progress"] = int(100 * (len(AI_TASKS) - len(todo) + n) / len(AI_TASKS))
            self._write_analysis(doc_id, a)
            self._save()
            chunks = idx.chunks[: task.get("lead_chunks", 0)] + idx.search(task["query"], k=6)
            seen, picked = set(), []
            for c in chunks:
                if c.id not in seen:
                    seen.add(c.id)
                    picked.append(c)
            context = context_block(picked, 6000)
            started = time.perf_counter()
            prompt = f"Document: {meta['name']}\n\nExcerpts:\n{context}\n\nTask: {task['prompt']}"
            try:
                level = (a.get("levels") or {}).get(task["key"], "standard")
                result, note = await self._run_task(prompt, task, level)
                result = _clean_refs(result, valid_refs)
                if task["key"] == "naming":
                    result = align_naming(result)
                a.setdefault("ai", {})[task["key"]] = result
                took = f"{time.perf_counter() - started:.0f} s"
                self._set_step(a, task["key"], "done", f"{took} · {note}" if note else took, level=level,
                               reason=note and ("The AI's list was longer than it could write in one answer, so the "
                                                "items it finished are shown. Press Fix to give it more room."))
            except Exception as exc:
                errors += 1
                log.warning("AI task %s failed: %s", task["key"], exc)
                short = str(exc).split(". ")[0][:80] or type(exc).__name__
                reason = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
                self._set_step(a, task["key"], "error", short, level=level,
                               reason=reason + " Press Fix to try again with more room for the answer.")
            self._write_analysis(doc_id, a)
        a.setdefault("timings", {})["ai_s"] = round(a.get("timings", {}).get("ai_s", 0) + time.perf_counter() - t0, 1)
        self._write_analysis(doc_id, a)
        meta["progress"] = 100
        meta["status"] = "error" if errors else "ready"
        meta["error"] = "Some sections could not be analyzed. Press Retry." if errors else None
        self._save()

    async def _run_task(self, prompt: str, task: dict, level: str = "standard") -> tuple[dict, str]:
        """Returns (result, note). On a cut-off answer: retry once asking for brevity, then keep partial items."""
        cfg = LEVELS.get(level, LEVELS["standard"])
        schema = scaled_schema(task["schema"], cfg["items"])
        limit = cfg["max_tokens"]
        try:
            return await llm.json_completion(self.engine.url(), ANALYSIS_SYSTEM, prompt, schema, limit), ""
        except llm.IncompleteJSON as first:
            log.info("task %s: %s; retrying briefer", task["key"], first.reason)
            brief = prompt + ("\n\nIMPORTANT: your previous answer was too long. Use at most 8 words per value "
                              "and at most 10 items per list.")
            try:
                return await llm.json_completion(self.engine.url(), ANALYSIS_SYSTEM, brief, schema, limit), ""
            except llm.IncompleteJSON as second:
                partial = second.partial or first.partial
                if partial and any(v for v in partial.values()):
                    return partial, "list shortened"
                raise second

    @staticmethod
    def _set_step(a: dict, key: str, state: str, detail: str, reason: str = "", level: str | None = None) -> None:
        for s in a.get("steps", []):
            if s["key"] == key:
                s["state"], s["detail"], s["reason"] = state, detail, reason
                if level:
                    s["level"] = level


# Standard meanings of ISO 19650 / common BEP naming fields (used when the AI's field list does not
# line up with the document's own pattern).
FIELD_MEANINGS = {
    "project": "Project code", "originator": "Organisation that produced the file",
    "volume": "Volume or system (part of the project)", "system": "Volume or system (part of the project)",
    "zone": "Zone or area", "building": "Building", "level": "Level or location", "location": "Level or location",
    "type": "Information type (model, drawing, report…)", "role": "Discipline or role", "discipline": "Discipline",
    "number": "Sequential number", "status": "Status / suitability code", "suitability": "Status / suitability code",
    "revision": "Revision", "classification": "Classification code", "sheet": "Sheet number",
}


def align_naming(nm: dict) -> dict:
    """Make the naming fields match the document's own pattern and example.

    Small models sometimes skip a field and shift the example values (e.g. put '03' under Volume).
    The pattern and the example are quoted from the document, so the fields can be rebuilt from
    them: one field per pattern part, with the matching part of the example.
    """
    pattern, example = (nm.get("pattern") or "").strip(), (nm.get("example") or "").strip()
    sep = next((c for c in ("-", "_") if c in pattern), None)
    if not nm.get("found") or not sep:
        return nm
    names = [t.strip() for t in pattern.split(sep) if t.strip()]
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", example)
    values = stem.split(sep) if stem else []
    if len(names) < 3 or (values and len(values) != len(names)):
        return nm                         # cannot line them up safely: keep the AI's version
    norm = lambda t: re.sub(r"[^a-z]", "", t.lower())   # noqa: E731
    fields = nm.get("fields") or []
    if [norm(f.get("field", "")) for f in fields] == [norm(n) for n in names]:
        meanings = [f.get("meaning", "") for f in fields]      # already aligned: keep the AI's wording
    else:
        by_name = {norm(f.get("field", "")): f.get("meaning", "") for f in fields}
        meanings = [FIELD_MEANINGS.get(norm(n)) or by_name.get(norm(n), "") for n in names]
    out = []
    for i, n in enumerate(names):
        m = re.sub(r"\s*\((?:e\.g\.|eg|for example)[^)]*\)", "", meanings[i] or "", flags=re.I).strip()
        if values:
            m = f"{m} (e.g., {values[i]})" if m else f"e.g., {values[i]}"
        out.append({"field": n, "meaning": m})
    return {**nm, "fields": out}


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(5):  # Windows: the target may be briefly locked by antivirus/indexer
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05 * (attempt + 1))


EMPTY_RE = re.compile(r"^(not (specified|stated|given|mentioned|provided|available)|n/?a|none|unknown|-+|—)\.?$", re.I)


def _clean_refs(obj, valid: set[str]):
    """Drop references the model made up; normalise '12' → 'p.12' when that page exists."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "ref" and isinstance(v, str):
                r = v.strip().strip("[]")
                if r.isdigit():
                    r = f"p.{r}"
                out[k] = r if r in valid else ""
            elif k == "summary" and isinstance(v, str):
                # inline citations inside the summary: keep only references that exist
                out[k] = re.sub(r"\s*\[([^\[\]]{1,12})\]", lambda m: m.group(0) if m.group(1) in valid else "", v).strip()
            elif isinstance(v, str):
                # other values: no inline citations (shown in their own column) and no filler words
                v = re.sub(r"\s*\[[^\[\]]{1,12}\]", "", v).strip()
                out[k] = "" if EMPTY_RE.match(v) else v
            else:
                out[k] = _clean_refs(v, valid)
        return out
    if isinstance(obj, list):
        return [_clean_refs(v, valid) for v in obj]
    return obj

