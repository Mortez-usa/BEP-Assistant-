"""Fast keyword retrieval (BM25) over document chunks, so the AI reads only the relevant parts.

No embedding model is needed: one AI model stays the whole "brain" of the app.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .extract import Extracted, ref_for

TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)*")
STOP = set("""a an the and or of to in on for by with at as is are be been was were this that these those it its
from into than then there their they them we our you your he she his her not no yes do does did shall must will should
may can could would has have had which who whom what when where why how all any each other such only also per via""".split())

SYNONYMS = {
    "lod": ["level", "detail", "development", "loin", "loi"],
    "naming": ["name", "names", "convention", "filename"],
    "cde": ["common", "data", "environment", "platform"],
    "clash": ["clashes", "coordination", "detection"],
    "deliverable": ["deliverables", "deliver", "submission", "milestone"],
    "role": ["roles", "responsibilities", "responsible", "manager", "coordinator"],
    "software": ["revit", "navisworks", "archicad", "tekla", "version", "versions"],
}


def tokens(text: str) -> list[str]:
    out = []
    for t in TOKEN_RE.findall(text.lower()):
        if t in STOP or len(t) < 2:
            continue
        if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.append(t)
    return out


@dataclass
class Chunk:
    id: int
    text: str
    ref: str
    page: int | None
    section: str


def make_chunks(doc: Extracted, target: int = 900) -> list[Chunk]:
    """Group consecutive blocks (same page / section) into ~target-character chunks."""
    chunks: list[Chunk] = []
    buf: list[str] = []
    first = None
    part = 1

    def flush():
        nonlocal buf, first
        if buf and first is not None:
            text = "\n".join(buf)
            chunks.append(Chunk(len(chunks), text, ref_for(first, part), first.page, first.section))
        buf, first = [], None

    for b in doc.blocks:
        if first is not None and (b.page != first.page or (b.heading and buf)
                                  or sum(len(x) for x in buf) + len(b.text) > target):
            flush()
            if b.page is None:
                part += 1
        if first is None:
            first = b
        if b.heading and first is not b and b.page is None:
            pass
        text = b.text
        if first.section and not buf and not b.heading and first.page is None:
            text = f"[{first.section}] {text}"
        buf.append(text)
    flush()
    return chunks


class Index:
    def __init__(self, chunks: list[Chunk], k1: float = 1.4, b: float = 0.75):
        self.chunks = chunks
        self.k1, self.b = k1, b
        self.tf = [Counter(tokens(c.text + " " + c.section)) for c in chunks]
        self.len = [sum(t.values()) for t in self.tf]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 1.0
        df: Counter = Counter()
        for t in self.tf:
            df.update(t.keys())
        n = len(chunks)
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}

    def search(self, query: str, k: int = 5, boost_sections: bool = True) -> list[Chunk]:
        q = tokens(query)
        expanded = list(q)
        for t in q:
            expanded += SYNONYMS.get(t, [])
        weights = Counter(expanded)
        scores = []
        for i, tf in enumerate(self.tf):
            s = 0.0
            for w, qw in weights.items():
                f = tf.get(w)
                if not f:
                    continue
                idf = self.idf.get(w, 0.0)
                s += qw * idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.len[i] / self.avg))
            if boost_sections and s and any(w in tokens(self.chunks[i].section) for w in q):
                s *= 1.3
            scores.append((s, i))
        scores.sort(reverse=True)
        return [self.chunks[i] for s, i in scores[:k] if s > 0]

    def by_ref(self, ref: str) -> list[Chunk]:
        return [c for c in self.chunks if c.ref == ref]


def context_block(chunks: list[Chunk], max_chars: int) -> str:
    """Format chunks for the prompt, labelled with their reference, within a character budget."""
    out, used = [], 0
    for c in chunks:
        text = c.text if len(c.text) <= 1600 else c.text[:1600] + "…"
        piece = f"[{c.ref}]{' (' + c.section + ')' if c.section else ''}\n{text}"
        if used + len(piece) > max_chars and out:
            break
        out.append(piece)
        used += len(piece)
    return "\n\n".join(out)
