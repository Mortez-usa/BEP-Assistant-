"""Generate a realistic sample BEP (PDF, DOCX, TXT) for tests and demos."""
from pathlib import Path

SECTIONS = [
 ("1 Introduction", ["This BIM Execution Plan (BEP) sets out how information will be managed on the Riverside Medical Center extension project for Riverside Health Trust (the appointing party).",
   "The project is a 6-storey, 24,000 m2 hospital extension delivered under ISO 19650-2:2018. Norde Architects is the lead appointed party.",
   "This BEP applies to all task teams and must be read together with the Exchange Information Requirements (EIR)."]),
 ("2 Project information", ["Project name: Riverside Medical Center Extension. Project code: RMC. Location: Riverside, United Kingdom.",
   "Key dates: Stage 3 completion March 2026, Stage 4 completion September 2026, Stage 5 start November 2026."]),
 ("3 Roles and responsibilities", ["The BIM Manager (J. Alvarez, Norde Architects) is responsible for maintaining this BEP, the project standards and the CDE workflow.",
   "The Architectural BIM Coordinator (S. Okafor) is responsible for model quality checks and weekly uploads.",
   "The MEP BIM Coordinator (L. Brandt, Halden Engineering) is responsible for clash resolution and achieving LOD 350 for services.",
   "The Information Manager (Riverside Health Trust) shall approve and publish information containers.",
   "Each task team leader shall nominate a BIM coordinator within 10 working days of appointment."]),
 ("4 Common Data Environment", ["All information shall be shared through Autodesk Construction Cloud (ACC Docs) using the WIP, Shared, Published and Archived states.",
   "Task teams must publish WIP models to the Shared area every Friday by 17:00.",
   "Models shall not be sent by email or file transfer services; the CDE is the only permitted exchange route.",
   "Folder structures in the CDE must not be modified without approval from the BIM Manager."]),
 ("5 Information standards", []),
 ("5.1 File naming", ["All files must be named in accordance with ISO 19650-2 using the fields Project-Originator-Volume-Level-Type-Role-Number.",
   "Example: RMC-NOR-ZZ-03-M3-A-0001.rvt is the architectural model for level 03 produced by Norde Architects.",
   "Do not use spaces or special characters in file names."]),
 ("5.2 Units and coordinates", ["All models shall use millimetres and the OSGB36 British National Grid via shared coordinates.",
   "All models must be linked by shared coordinates from the project Survey Point.",
   "Do not move or rotate the Project Base Point or the Survey Point after the coordination model has been issued."]),
 ("6 Software and modelling", ["All disciplines shall author models in Autodesk Revit 2024. Software versions must not be upgraded during the project without written approval from the BIM Manager.",
   "Coordination will be carried out in Navisworks Manage 2024.",
   "Models should be purged of unused families and views before sharing.",
   "Custom parameters should use the project shared parameter file.",
   "Linked models must not be bound or exploded, and CAD files shall not be imported into the project environment.",
   "In-place families should not be used for repeated elements.",
   "Models with more than 200 warnings shall not be shared."]),
 ("7 Model coordination", ["Clash detection shall be run weekly by the BIM coordinators.",
   "Critical clashes must be resolved within 5 working days of being reported.",
   "All coordination issues should be recorded as BCF issues in the issue tracker."]),
 ("8 Deliverables and level of detail", ["At Stage 3 models shall reach LOD 300 for all disciplines.",
   "At Stage 4 MEP services must reach LOD 350, including hangers and access zones.",
   "Each discipline shall export an IFC 4 Reference View with every milestone issue.",
   "COBie data is required at Stage 6 handover in XLSX format.",
   "A federated NWD model will be issued weekly."]),
]

def all_text(md=False):
    lines = ["Riverside Medical Center - BIM Execution Plan", "Version 2.3 - 12 March 2026", ""]
    for h, paras in SECTIONS:
        lines += [("## " if md else "") + h, ""]
        for p in paras:
            lines += [p, ""]
    return "\n".join(lines)

def make(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    (out / "sample_bep.txt").write_text(all_text(), encoding="utf-8")
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak
    ss = getSampleStyleSheet()
    story = [Paragraph("Riverside Medical Center - BIM Execution Plan", ss["Title"]), Paragraph("Version 2.3 - 12 March 2026", ss["Normal"]), PageBreak()]
    for i, (h, paras) in enumerate(SECTIONS):
        story.append(Paragraph(h, ss["Heading2"]))
        for p in paras:
            story += [Paragraph(p, ss["BodyText"]), Spacer(1, 6)]
        if i % 2 == 1:
            story.append(PageBreak())
    def footer(c, d):
        c.setFont("Helvetica", 8); c.drawString(40, 20, f"RMC BEP v2.3 - Page {d.page}")
    SimpleDocTemplate(str(out / "sample_bep.pdf"), pagesize=A4).build(story, onFirstPage=footer, onLaterPages=footer)
    import docx
    d = docx.Document(); d.add_heading("Riverside Medical Center - BIM Execution Plan", 0)
    for h, paras in SECTIONS:
        d.add_heading(h, level=2 if "." in h.split()[0] else 1)
        for p in paras:
            d.add_paragraph(p)
    t = d.add_table(rows=2, cols=3); t.cell(0,0).text="Role"; t.cell(0,1).text="Who"; t.cell(0,2).text="Responsibility"
    t.cell(1,0).text="BIM Manager"; t.cell(1,1).text="J. Alvarez"; t.cell(1,2).text="BEP and CDE workflow"
    d.save(str(out / "sample_bep.docx"))

if __name__ == "__main__":
    make(Path(__file__).parent / "samples")
