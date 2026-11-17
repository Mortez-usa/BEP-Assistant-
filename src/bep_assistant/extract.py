"""Turn PDF / DOCX / TXT / MD / RTF / HTML files into text blocks with a citable reference.

Every block carries:
  ref      what answers cite: "p.12" for PDFs, otherwise the section ("§5.1") or "part 3"
  page     page number (PDF) or None
  section  nearest numbered heading, e.g. "5.1 File naming"
"""

from __future__ import annotations

import html
import re
import zipfile
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

SUPPORTED = {".pdf", ".docx", ".txt", ".md", ".markdown", ".rtf", ".html", ".htm", ".csv", ".log"}

HEADING_RE = re.compile(r"^\s*((?:\d{1,2}\.){0,3}\d{1,2})\.?\s+([A-Z][^\n]{2,90})$")


class ExtractError(Exception):
    pass


@dataclass
class Block:
    text: str
    page: int | None = None
    section: str = ""
    heading: bool = False


@dataclass
class Extracted:
    blocks: list[Block] = field(default_factory=list)
    pages: int = 0          # PDF pages, or 0 for unpaginated formats
    kind: str = ""

    def to_dict(self) -> dict:
        return {"blocks": [asdict(b) for b in self.blocks], "pages": self.pages, "kind": self.kind}

    @staticmethod
    def from_dict(d: dict) -> "Extracted":
        return Extracted([Block(**b) for b in d["blocks"]], d.get("pages", 0), d.get("kind", ""))

    @property
    def char_count(self) -> int:
        return sum(len(b.text) for b in self.blocks)


def section_number(section: str) -> str:
    return section.split(" ", 1)[0] if section and section[0].isdigit() else ""


def ref_for(block: Block, part: int | None = None) -> str:
    if block.page:
        return f"p.{block.page}"
    num = section_number(block.section)
    if num:
        return f"§{num}"
    return f"part {part}" if part else "doc"


def _looks_like_heading(line: str) -> str | None:
    m = HEADING_RE.match(line)
    if not m:
        return None
    title = m.group(2).strip()
    if title.endswith((".", ",", ";", ":")) or len(title.split()) > 12:
        return None
    if re.search(r"\b(shall|must|will|should)\b", title, re.I):
        return None
    num = m.group(1)
    if int(num.split(".")[0]) > 40:
        return None
    return f"{num} {title}"


def _paragraphs(text: str) -> list[str]:
    """Join hard-wrapped lines into paragraphs; keep headings and bullets as their own lines."""
    out: list[str] = []
    cur: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            if cur:
                out.append(" ".join(cur))
                cur = []
            continue
        starts_new = bool(re.match(r"^([-•▪●*–]|\(?[a-z0-9]{1,3}[.)])\s+", line)) or _looks_like_heading(line)
        if starts_new and cur:
            out.append(" ".join(cur))
            cur = []
        if cur and cur[-1].endswith("-") and not cur[-1].endswith(" -"):
            cur[-1] = cur[-1][:-1] + line  # de-hyphenate
        else:
            cur.append(line)
        if _looks_like_heading(line) or line.endswith((".", ":", "?", "!")):
            out.append(" ".join(cur))
            cur = []
    if cur:
        out.append(" ".join(cur))
    return [p for p in (re.sub(r"\s+", " ", p).strip() for p in out) if p]


def _blocks_from_text(text: str, page: int | None, state: dict) -> list[Block]:
    blocks = []
    for para in _paragraphs(text):
        h = _looks_like_heading(para)
        if h:
            state["section"] = h
            blocks.append(Block(para, page, h, heading=True))
        else:
            blocks.append(Block(para, page, state.get("section", "")))
    return blocks


# ------------------------------------------------------------------------------ formats

def _pdf(path: Path) -> Extracted:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:  # pragma: no cover
        raise ExtractError("PDF support is missing (pypdfium2).") from exc
    try:
        pdf = pdfium.PdfDocument(str(path))
    except Exception as exc:
        detail = str(exc).lower()
        if "password" in detail:
            raise ExtractError("This PDF is password-protected. Save an unprotected copy and add that.") from exc
        raise ExtractError("This PDF could not be opened. It may be damaged or not a real PDF.") from exc
    pages: list[str] = []
    try:
        for i in range(len(pdf)):
            page = pdf[i]
            tp = page.get_textpage()
            pages.append(tp.get_text_bounded())
            tp.close()
            page.close()
    finally:
        pdf.close()
    n = len(pages)
    if sum(len(p.strip()) for p in pages) < 40 * max(1, n):
        raise ExtractError("This PDF has almost no selectable text (it is probably scanned images). "
                           "Run it through OCR first, e.g. in Acrobat: Scan & OCR → Recognize text.")
    pages = _strip_headers_footers(pages)
    state: dict = {}
    blocks: list[Block] = []
    for i, text in enumerate(pages):
        blocks += _blocks_from_text(text, i + 1, state)
    return Extracted(blocks, n, "pdf")


def _strip_headers_footers(pages: list[str]) -> list[str]:
    """Drop lines that repeat on most pages, e.g. 'Project X – BEP v2 – Page 4 of 30'."""
    if len(pages) < 3:
        return pages
    norm = lambda t: re.sub(r"\d+", "#", t.strip().lower())  # noqa: E731
    seen: dict[str, int] = {}
    for p in pages:
        lines = [l for l in p.replace("\r", "").split("\n") if l.strip()]
        for l in set(norm(x) for x in lines[:3] + lines[-3:]):
            if len(l) < 140:
                seen[l] = seen.get(l, 0) + 1
    repeated = {k for k, v in seen.items() if v >= max(3, len(pages) * 0.5)}
    if not repeated:
        return pages
    return ["\n".join(l for l in p.replace("\r", "").split("\n") if norm(l) not in repeated) for p in pages]


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx(path: Path) -> Extracted:
    try:
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        raise ExtractError(f"This Word file could not be read ({exc}).") from exc
    body = root.find(f"{W}body")
    state: dict = {}
    blocks: list[Block] = []

    def para_text(p) -> str:
        parts = []
        for node in p.iter():
            if node.tag == f"{W}t" and node.text:
                parts.append(node.text)
            elif node.tag in (f"{W}tab",):
                parts.append(" ")
            elif node.tag in (f"{W}br", f"{W}cr"):
                parts.append(" ")
        return re.sub(r"\s+", " ", "".join(parts)).strip()

    def heading_level(p) -> int | None:
        st = p.find(f"{W}pPr/{W}pStyle")
        if st is not None:
            m = re.match(r"(?i)heading\s*(\d)|titre(\d)|überschrift(\d)", st.get(f"{W}val", ""))
            if m:
                return int(next(g for g in m.groups() if g))
        return None

    counters = [0, 0, 0, 0]
    for child in body if body is not None else []:
        if child.tag == f"{W}p":
            text = para_text(child)
            if not text:
                continue
            lvl = heading_level(child)
            if lvl and lvl <= 4:
                if not re.match(r"^\d", text):  # auto-numbered headings: rebuild the number
                    counters[lvl - 1] += 1
                    for k in range(lvl, 4):
                        counters[k] = 0
                    text = ".".join(str(c) for c in counters[:lvl]) + " " + text
                state["section"] = text[:100]
                blocks.append(Block(text, None, state["section"], heading=True))
            else:
                h = _looks_like_heading(text)
                if h:
                    state["section"] = h
                blocks.append(Block(text, None, state.get("section", ""), heading=bool(h)))
        elif child.tag == f"{W}tbl":
            for row in child.iter(f"{W}tr"):
                cells = [para_text(tc) for tc in row.iter(f"{W}tc")]
                cells = [c for c in cells if c]
                if cells:
                    blocks.append(Block(" | ".join(cells), None, state.get("section", "")))
    if not blocks:
        raise ExtractError("This Word file contains no text.")
    return Extracted(blocks, 0, "docx")


def _decode(data: bytes) -> str:
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(enc, "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def _text(path: Path, kind: str) -> Extracted:
    text = _decode(path.read_bytes())
    if kind == "md":
        # markdown headings "## 5.1 Naming" -> "5.1 Naming"; drop emphasis markers
        text = re.sub(r"(?m)^#{1,6}\s+", "", text)
        text = re.sub(r"\*\*|__", "", text)
    state: dict = {}
    blocks = _blocks_from_text(text, None, state)
    if not blocks:
        raise ExtractError("This file is empty.")
    return Extracted(blocks, 0, kind)


def rtf_to_text(rtf: str) -> str:
    """Minimal RTF → text (handles groups, control words, \\'hh and \\uN escapes)."""
    skip_dests = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer", "listtable",
                  "listoverridetable", "rsidtbl", "generator", "xmlnstbl", "themedata", "colorschememapping",
                  "datastore", "latentstyles", "pgdsctbl", "object", "fldinst"}
    out, stack, ignorable, uc_skip = [], [], False, 0
    i, n = 0, len(rtf)
    while i < n:
        c = rtf[i]
        if c == "{":
            stack.append(ignorable)
            i += 1
        elif c == "}":
            ignorable = stack.pop() if stack else False
            i += 1
        elif c == "\\":
            i += 1
            if i >= n:
                break
            c = rtf[i]
            if c in "\\{}":
                if not ignorable:
                    out.append(c)
                i += 1
            elif c == "'":
                if not ignorable:
                    try:
                        out.append(bytes([int(rtf[i + 1:i + 3], 16)]).decode("cp1252"))
                    except ValueError:
                        pass
                i += 3
            elif c == "*":
                ignorable = True
                i += 1
            elif c.isalpha():
                m = re.match(r"([a-zA-Z]+)(-?\d+)? ?", rtf[i:])
                word, arg = m.group(1), m.group(2)
                i += m.end()
                if word in skip_dests:
                    ignorable = True
                elif word in ("par", "line", "row"):
                    if not ignorable:
                        out.append("\n")
                elif word == "tab" or word == "cell":
                    if not ignorable:
                        out.append(" ")
                elif word == "u" and arg is not None:
                    if not ignorable:
                        out.append(chr(int(arg) % 65536))
                    uc_skip = 1
                if uc_skip and word != "u":
                    pass
            else:
                if c == "~" and not ignorable:
                    out.append(" ")
                i += 1
        elif c in "\r\n":
            i += 1
        else:
            if uc_skip:
                uc_skip -= 1
            elif not ignorable:
                out.append(c)
            i += 1
    return "".join(out)


class _HTMLText(HTMLParser):
    BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section", "article", "table"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n\n" if tag != "br" else "\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def extract(path: str | Path) -> Extracted:
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise ExtractError(f"Unsupported file type {ext!r}. Use PDF, DOCX, TXT, MD, RTF or HTML.")
    if ext == ".pdf":
        return _pdf(path)
    if ext == ".docx":
        return _docx(path)
    if ext == ".rtf":
        text = rtf_to_text(_decode(path.read_bytes()))
        res = _blocks_from_text(text, None, {})
        if not res:
            raise ExtractError("This RTF file contains no text.")
        return Extracted(res, 0, "rtf")
    if ext in (".html", ".htm"):
        p = _HTMLText()
        p.feed(_decode(path.read_bytes()))
        res = _blocks_from_text(html.unescape("".join(p.parts)), None, {})
        if not res:
            raise ExtractError("This HTML file contains no text.")
        return Extracted(res, 0, "html")
    return _text(path, "md" if ext in (".md", ".markdown") else "txt")
