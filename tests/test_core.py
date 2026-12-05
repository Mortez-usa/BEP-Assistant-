import pytest

from bep_assistant.extract import ExtractError, extract, rtf_to_text
from bep_assistant.library import _clean_refs
from bep_assistant.retrieval import Index, make_chunks
from bep_assistant.rules import classify, find_rules, naming_examples, quick_facts, split_sentences


@pytest.mark.parametrize("ext", ["pdf", "docx", "txt"])
def test_same_rules_from_every_format(samples, ext):
    doc = extract(samples / f"sample_bep.{ext}")
    rules = find_rules(doc)
    kinds = {k: sum(r.kind == k for r in rules) for k in ("must", "do", "dont")}
    assert kinds == {"must": 18, "do": 3, "dont": 8}
    texts = [r.text for r in rules]
    assert "Do not use spaces or special characters in file names." in texts
    assert any(t.startswith("The BIM Manager (J. Alvarez") for t in texts)  # initials don't split sentences


def test_pdf_refs_sections_and_footer_removed(samples):
    doc = extract(samples / "sample_bep.pdf")
    assert doc.pages == 6
    assert not any("Page" in b.text and "RMC BEP" in b.text for b in doc.blocks)  # repeated footer stripped
    r = next(r for r in find_rules(doc) if "spaces or special characters" in r.text)
    assert r.ref == "§5.1 p.4" and r.page == 4 and r.section.startswith("5.1")


def test_docx_sections_and_tables(samples):
    doc = extract(samples / "sample_bep.docx")
    assert any(b.heading and b.section.startswith("5.1") for b in doc.blocks)
    assert any("BIM Manager | J. Alvarez" in b.text for b in doc.blocks)
    r = next(r for r in find_rules(doc) if "spaces or special characters" in r.text)
    assert r.ref == "§5.1"


@pytest.mark.parametrize("sentence,kind", [
    ("Models shall not be sent by email.", "dont"),
    ("Do not move the survey point.", "dont"),
    ("CAD imports are prohibited in project files.", "dont"),
    ("All files must follow the naming convention.", "must"),
    ("COBie data is required at handover.", "must"),
    ("Models should be purged before sharing.", "do"),
    ("Ensure all views are named per the template.", "do"),
    ("The project is located in Leeds.", None),
])
def test_classify(sentence, kind):
    assert classify(sentence) == kind


def test_split_sentences_keeps_abbreviations():
    assert split_sentences("Use e.g. Revit. Contact J. Smith now. Done.") == ["Use e.g. Revit.", "Contact J. Smith now.", "Done."]


def test_quick_facts_and_naming(samples):
    doc = extract(samples / "sample_bep.pdf")
    facts = {f["label"]: f["values"] for f in quick_facts(doc)}
    assert "Autodesk Revit 2024" in facts["Authoring software"]
    assert "Autodesk Construction Cloud" in facts["CDE"]
    assert facts["Standard"][0].startswith("ISO 19650")
    assert naming_examples(doc)[0]["example"] == "RMC-NOR-ZZ-03-M3-A-0001.rvt"


def test_retrieval_finds_relevant_page(samples):
    idx = Index(make_chunks(extract(samples / "sample_bep.pdf")))
    assert idx.search("What LOD must MEP reach at stage 4?", 1)[0].ref == "p.6"
    assert idx.search("can I email models?", 1)[0].ref == "p.3"
    assert idx.by_ref("p.4")


def test_rtf_html_md(tmp_path):
    rtf = tmp_path / "a.rtf"
    rtf.write_text(r"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0 Models \b shall\b0  not be emailed.\par Caf\'e9 \u8211? ok.\par}",
                   encoding="utf-8")
    assert "Models shall not be emailed." in rtf_to_text(rtf.read_text())
    assert find_rules(extract(rtf))[0].kind == "dont"
    h = tmp_path / "a.html"
    h.write_text("<html><style>x{}</style><body><h2>4 CDE</h2><p>Files must be uploaded on Fridays.</p><script>bad()</script></body></html>",
                 encoding="utf-8")
    rules = find_rules(extract(h))
    assert rules[0].text == "Files must be uploaded on Fridays." and rules[0].ref == "§4"
    m = tmp_path / "a.md"
    m.write_text("# 2 Naming\n\n**Do not** use spaces in names.\n", encoding="utf-8")
    assert find_rules(extract(m))[0].kind == "dont"


def test_bad_files(tmp_path):
    (tmp_path / "x.xyz").write_text("hi")
    with pytest.raises(ExtractError, match="Unsupported"):
        extract(tmp_path / "x.xyz")
    (tmp_path / "x.pdf").write_bytes(b"not a pdf")
    with pytest.raises(ExtractError):
        extract(tmp_path / "x.pdf")
    (tmp_path / "x.docx").write_bytes(b"PK broken")
    with pytest.raises(ExtractError):
        extract(tmp_path / "x.docx")


def test_clean_refs_drops_invented_references():
    out = _clean_refs({"summary": "A [p.2] B [p.99]", "ref": "4", "facts": [{"value": "x [p.2]", "ref": "p.77"}],
                       "lod": "Not specified"}, {"p.2", "p.4"})
    assert out == {"summary": "A [p.2] B", "ref": "p.4", "facts": [{"value": "x", "ref": ""}], "lod": ""}
