"""Instant (no-AI) extraction of obligations from a BEP: MUST / DO / DON'T sentences, plus quick facts.

The sentences are quoted exactly as written, with page/section references, so the list can be
trusted for compliance; the AI is only used for summaries and structured sections.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .extract import Block, Extracted, ref_for, section_number

_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z(\"'“‘])")
_NO_BREAK_END = re.compile(r"(\b[A-Z]\.|\b(e\.g|i\.e|etc|no|nr|fig|approx|incl|ref|cl|sec|vol|rev|mr|mrs|ms|dr|st)\.)$", re.I)


def split_sentences(text: str) -> list[str]:
    """Sentence split that does not break after initials ("J. Alvarez") or common abbreviations."""
    out: list[str] = []
    for piece in _SPLIT.split(text):
        if out and _NO_BREAK_END.search(out[-1]):
            out[-1] = out[-1] + " " + piece
        else:
            out.append(piece)
    return out

DONT_PATTERNS = [
    r"\b(shall|must|will|should|may|can)\s+not\b", r"\b(shan't|mustn't|shouldn't|cannot|can't)\b",
    r"^\s*(do\s+not|don't|never|avoid)\b", r"\bis\s+(not\s+(permitted|allowed|acceptable)|prohibited|forbidden)\b",
    r"\bare\s+(not\s+(permitted|allowed|acceptable)|prohibited|forbidden)\b", r"\bno\s+\w+(\s+\w+)?\s+(shall|may|is|are)\s+(be\s+)?(permitted|allowed|used)\b",
    r"\bunder no circumstances\b", r"\bnot\s+be\s+(used|permitted|allowed|shared|issued|modified|moved)\b",
]
MUST_PATTERNS = [
    r"\b(shall|must)\b", r"\b(is|are)\s+(required|mandatory|obliged)\b", r"\brequired\s+to\b", r"\bmandatory\b",
    r"\bit is (a )?requirement\b", r"\bwill be required\b", r"\bresponsible for\b",
]
DO_PATTERNS = [
    r"\bshould\b", r"\b(is|are)\s+(recommended|encouraged|advised)\b", r"\bbest practice\b", r"\bgood practice\b",
    r"^\s*(ensure|always|use|check|verify|purge|review|keep|name|record|log|upload|coordinate|follow)\b",
]

DISCIPLINES = {
    "Architecture": r"\barchitect(ure|ural|s)?\b",
    "Structure": r"\bstructur(e|al)\b|\bengineer of record\b",
    "MEP": r"\b(mep|mechanical|electrical|plumbing|hvac|services engineer|building services)\b",
    "Civil": r"\b(civil|infrastructure|landscape)\b",
    "Contractor": r"\b(contractor|subcontractor|supply chain|fabricat\w*)\b",
    "BIM coordination": r"\b(bim (manager|coordinator)s?|information manager|coordinators?|task team)\b",
    "Client": r"\b(client|employer|appointing party|owner)\b",
}

_comp = lambda ps: [re.compile(p, re.I) for p in ps]  # noqa: E731
DONT_RE, MUST_RE, DO_RE = _comp(DONT_PATTERNS), _comp(MUST_PATTERNS), _comp(DO_PATTERNS)
DISC_RE = {k: re.compile(v, re.I) for k, v in DISCIPLINES.items()}
KEYWORD_RE = re.compile(
    r"\b(shall not|must not|will not|should not|may not|cannot|can not|do not|don't|never|not permitted|"
    r"not allowed|prohibited|forbidden|shall|must|required|mandatory|should|recommended|ensure|always)\b", re.I)

# Statements that use these words but are not instructions.
NOISE_RE = re.compile(r"^(table|figure|fig\.|contents|page \d|appendix [a-z]\b)", re.I)


@dataclass
class Rule:
    kind: str          # must | do | dont
    text: str
    ref: str           # "§5.1 p.18", "p.18", "§5.1"
    page: int | None
    section: str
    disciplines: list[str]

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def classify(sentence: str) -> str | None:
    s = sentence.strip()
    if any(r.search(s) for r in DONT_RE):
        return "dont"
    if any(r.search(s) for r in MUST_RE):
        return "must"
    if any(r.search(s) for r in DO_RE):
        return "do"
    return None


def disciplines_of(sentence: str, section: str) -> list[str]:
    found = [k for k, r in DISC_RE.items() if r.search(sentence)]
    if not found:
        found = [k for k, r in DISC_RE.items() if r.search(section)]
    return found[:3] or ["All"]


def _clean(sentence: str) -> str:
    s = re.sub(r"^\s*([-•▪●*–]|\(?[a-z0-9]{1,3}[.)])\s+", "", sentence).strip()
    s = re.sub(r"\s+", " ", s)
    return s[0].upper() + s[1:] if s else s


def find_rules(doc: Extracted, limit: int = 400) -> list[Rule]:
    rules: list[Rule] = []
    seen: set[str] = set()
    part = 0
    for b in doc.blocks:
        if b.heading:
            part += 1
            continue
        for sent in split_sentences(b.text):
            s = _clean(sent)
            if not (25 <= len(s) <= 450) or NOISE_RE.match(s):
                continue
            kind = classify(s)
            if not kind:
                continue
            key = re.sub(r"\W+", "", s.lower())[:160]
            if key in seen:
                continue
            seen.add(key)
            num = section_number(b.section)
            ref = " ".join(x for x in (f"§{num}" if num else "", f"p.{b.page}" if b.page else "") if x) \
                or ref_for(b, part or 1)
            rules.append(Rule(kind, s, ref, b.page, b.section, disciplines_of(s, b.section)))
            if len(rules) >= limit:
                return rules
    return rules


# ---------------------------------------------------------------------------- quick facts

FACT_PATTERNS = [
    ("Standard", r"\b(ISO\s?19650(?:-\d)?(?::\d{4})?|PAS\s?1192(?:-\d)?|BS\s?1192|NBIMS|AIA\s?E20\d)\b"),
    ("CDE", r"\b(Autodesk Construction Cloud|ACC Docs|BIM\s?360|Aconex|ProjectWise|Trimble Connect|Viewpoint|"
            r"Asite|SharePoint|Procore|Bentley iTwin|Revizto|Dalux|Newforma)\b"),
    ("Authoring software", r"\b((?:Autodesk\s)?Revit(?:\s20\d\d)?|ArchiCAD(?:\s\d{2})?|Tekla Structures(?:\s20\d\d)?|"
                           r"Civil\s3D(?:\s20\d\d)?|MicroStation|OpenBuildings|Allplan|Vectorworks|AutoCAD(?:\s20\d\d)?)\b"),
    ("Coordination", r"\b(Navisworks(?:\s(?:Manage|Simulate))?(?:\s20\d\d)?|Solibri(?:\sOffice)?|BIMcollab|Revizto|"
                     r"Autodesk Model Coordination)\b"),
    ("Exchange formats", r"\b(IFC\s?(?:2x3|4(?:\.\d)?|4x3)?(?:\s(?:Reference|Coordination|Design Transfer)\sView)?|"
                         r"COBie|BCF|NWC|NWD|DWG|DGN)\b"),
    ("Level of detail", r"\b(LOD\s?\d{3}|LOI\s?\d|LOIN|Level of Information Need)\b"),
]


def quick_facts(doc: Extracted, max_values: int = 4) -> list[dict]:
    """Frequency-ranked mentions of standards, software, CDE, formats, LOD (instant, no AI)."""
    text_by_ref: list[tuple[str, str]] = [(b.text, f"p.{b.page}" if b.page else ref_for(b)) for b in doc.blocks]
    facts = []
    for label, pat in FACT_PATTERNS:
        rx = re.compile(pat, re.I)
        counts: dict[str, list] = {}
        for text, ref in text_by_ref:
            for m in rx.finditer(text):
                v = re.sub(r"\s+", " ", m.group(1)).strip()
                key = v.lower().replace(" ", "")
                counts.setdefault(key, [v, 0, ref])
                counts[key][1] += 1
        if counts:
            ranked = sorted(counts.values(), key=lambda x: -x[1])[:max_values]
            facts.append({"label": label, "values": [r[0] for r in ranked], "ref": ranked[0][2]})
    return facts


NAMING_RE = re.compile(r"\b([A-Z0-9]{2,8}(?:[-_][A-Z0-9]{1,8}){4,8})(\.(?:rvt|ifc|nwc|nwd|dwg|pdf|dgn))?\b")


def naming_examples(doc: Extracted, limit: int = 3) -> list[dict]:
    out, seen = [], set()
    for b in doc.blocks:
        for m in NAMING_RE.finditer(b.text):
            v = m.group(0)
            if v in seen or not re.search(r"[A-Z]", v):
                continue
            seen.add(v)
            out.append({"example": v, "ref": f"p.{b.page}" if b.page else ref_for(b)})
            if len(out) >= limit:
                return out
    return out


def highlight_keywords(text: str) -> list[tuple[str, bool]]:
    """Split text into (piece, is_keyword) for UI emphasis of shall/must/do not…"""
    pieces, last = [], 0
    for m in KEYWORD_RE.finditer(text):
        if m.start() > last:
            pieces.append((text[last:m.start()], False))
        pieces.append((m.group(0), True))
        last = m.end()
    pieces.append((text[last:], False))
    return [p for p in pieces if p[0]]


def summarize_counts(rules: list[Rule]) -> dict:
    c = {"must": 0, "do": 0, "dont": 0}
    for r in rules:
        c[r.kind] += 1
    return c


__all__ = ["Rule", "find_rules", "quick_facts", "naming_examples", "classify", "Block"]
