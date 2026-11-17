"""Question answering about one document: retrieve the relevant excerpts, stream a cited answer."""

from __future__ import annotations

import json
import re
import time
from typing import AsyncIterator

from . import llm
from .retrieval import context_block

SYSTEM = (
    "You are BEP Assistant, an expert in BIM, ISO 19650 and BIM Execution Plans. You answer questions about "
    "ONE document using ONLY the excerpts given with each question. Each excerpt starts with its reference "
    "in square brackets, like [p.12] or [§5.1]. Put the matching reference in square brackets right after "
    "each fact you use, e.g. 'Models must be uploaded every Friday [p.26].' If the excerpts do not contain "
    "the answer, say that you could not find it in this document - never guess or use outside knowledge "
    "about this project. Be concise and practical. Use short bullet lists for several items. "
    "Answer in the language of the question."
)

SUMMARY_WORDS = re.compile(r"\b(summar\w*|overview|main points|key points|tl;?dr|what is this (document|file)|"
                           r"in short|brief)\b", re.I)
RULE_WORDS = re.compile(r"\b(checklist|rules?|must|mustn't|shall|do'?s|don'?ts?|requirements?|obligations?|"
                        r"allowed|forbidden|prohibited|not permitted)\b", re.I)
MAX_HISTORY_TURNS = 3
CONTEXT_CHARS = 4200


def load_history(path) -> list[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save_history(path, history: list[dict]) -> None:
    path.write_text(json.dumps(history[-60:]), encoding="utf-8")


def build_context(question: str, idx, analysis: dict, history: list[dict]) -> tuple[str, list[str]]:
    """Pick excerpts for this question. Follow-up questions also search with the previous question."""
    query = question
    if history and len(question.split()) < 8:
        prev = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
        query = f"{question} {prev}"
    parts: list[str] = []
    if SUMMARY_WORDS.search(question):
        ov = (analysis.get("ai") or {}).get("overview") or {}
        if ov.get("summary"):
            parts.append(f"[doc] (overview prepared earlier)\n{ov['summary']}")
        heads, seen = [], set()
        for c in idx.chunks:  # first excerpt of every section gives a whole-document view
            if c.section not in seen:
                seen.add(c.section)
                heads.append(c)
        chunks = heads
        budget = CONTEXT_CHARS + 1800
    else:
        chunks = idx.search(query, k=5)
        budget = CONTEXT_CHARS
    if RULE_WORDS.search(question) and analysis.get("rules"):
        wanted = idx.search(query, k=3)
        sections = {c.section for c in wanted}
        rules = [r for r in analysis["rules"] if not sections or r["section"] in sections] or analysis["rules"]
        lines = [f"- ({r['kind'].upper()}) {r['text']} [{r['ref'].split()[-1]}]" for r in rules[:25]]
        parts.append("[doc] (rules found in the document)\n" + "\n".join(lines))
    ctx = context_block(chunks, budget - sum(len(p) for p in parts))
    if ctx:
        parts.append(ctx)
    refs = [c.ref for c in chunks]
    return "\n\n".join(parts), refs


async def answer(base_url: str, doc_name: str, question: str, idx, analysis: dict,
                 history: list[dict]) -> AsyncIterator[dict]:
    context, refs = build_context(question, idx, analysis, history)
    if not context.strip():
        yield {"type": "text", "text": "I couldn't find anything about that in this document."}
        return
    msgs = [{"role": "system", "content": SYSTEM}]
    for m in history[-2 * MAX_HISTORY_TURNS:]:
        msgs.append({"role": m["role"], "content": m["content"]})
    msgs.append({"role": "user", "content": f"Document: {doc_name}\n\nExcerpts:\n{context}\n\nQuestion: {question}"})
    t0 = time.perf_counter()
    first = None
    async for piece in llm.stream_chat(base_url, msgs, temperature=0.2, max_tokens=900):
        if first is None:
            first = time.perf_counter() - t0
        yield {"type": "text", "text": piece}
    yield {"type": "meta", "first_token_s": round(first or 0, 2), "refs": refs}
