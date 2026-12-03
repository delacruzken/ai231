"""Shared in-memory document builders for MEX4 tests and the eval corpus.

Everything is generated in code (no binary assets): OOXML zips for docx, pptx and
xlsx, a minimal one-font PDF, and plain md/csv/txt text.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any




def _docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def _pptx(slides: list[list[str]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, lines in enumerate(slides, 1):
            paras = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in lines)
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                f"<p:cSld><p:spTree>{paras}</p:spTree></p:cSld></p:sld>"
            )
            z.writestr(f"ppt/slides/slide{i}.xml", xml)
    return buf.getvalue()


def _xlsx(sheets: dict[str, list[list[Any]]]) -> bytes:
    shared: list[str] = []

    def sst(s: str) -> int:
        if s not in shared:
            shared.append(s)
        return shared.index(s)

    buf = io.BytesIO()
    names = list(sheets)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        sheet_entries = "".join(
            f'<sheet name="{n}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(names, 1)
        )
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{sheet_entries}</sheets></workbook>",
        )
        rels = "".join(
            f'<Relationship Id="rId{i}" Type="worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i, _ in enumerate(names, 1)
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{rels}</Relationships>",
        )
        for i, name in enumerate(names, 1):
            rows_xml = []
            for r_i, row in enumerate(sheets[name], 1):
                cells = []
                for c_i, val in enumerate(row):
                    ref = f"{chr(64 + c_i + 1)}{r_i}"
                    if val is None or val == "":
                        continue
                    if isinstance(val, str):
                        cells.append(f'<c r="{ref}" t="s"><v>{sst(val)}</v></c>')
                    else:
                        cells.append(f'<c r="{ref}"><v>{val}</v></c>')
                rows_xml.append(f'<row r="{r_i}">{"".join(cells)}</row>')
            z.writestr(
                f"xl/worksheets/sheet{i}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(rows_xml)}</sheetData></worksheet>",
            )
        z.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            + "".join(f"<si><t>{s}</t></si>" for s in shared)
            + "</sst>",
        )
    return buf.getvalue()


def _pdf(pages: list[str]) -> bytes:
    """Minimal one-font PDF with a text line per page."""
    n = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(pages):
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def _zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


def _sample_zip(path: Path) -> Path:
    csv = b"Product,Region,Units\nWidget A,North,12\nWidget B,South,30\nGizmo,East,7\n"
    md = b"# Handbook\n\nThe warranty period is 24 months for all widgets.\n\nReference code 4471 applies to returns.\n"
    return _zip(
        path,
        {
            "sales/pricing.csv": csv,
            "docs/handbook.md": md,
            "docs/memo.docx": _docx(["Quarterly memo.", "Widget A margin improved to 41 percent."]),
        },
    )




# Eval corpus: fictional company "Harbor Lane Hardware". Facts are chosen so each question
# has one answer in one file (or two files for multi-document questions). The
# notes/old_q2.md file is a deliberate distractor with a conflicting revenue figure.
EVAL_FILES: dict[str, bytes] = {
    "policies/returns_policy.md": (
        "# Returns policy\n\n"
        "Items may be returned within 30 days of purchase with a receipt.\n\n"
        "A restocking fee of 15% applies to opened power tools. "
        "Write return reference RP-7741 on the slip.\n"
    ).encode(),
    "policies/warranty.txt": (
        "Warranty terms\n\n"
        "Power tools carry a warranty of 3 years from the purchase date.\n"
        "Hand tools carry a lifetime warranty. Claims need the original receipt and "
        "warranty reference WR-2209.\n"
    ).encode(),
    "sales/q3_sales.csv": (
        "Store,Region,Q3 Revenue PHP,Units\n"
        "Cebu Store,Visayas,1820000,640\n"
        "Davao Store,Mindanao,1375000,510\n"
        "Manila Store,Luzon,2469000,905\n"
        "Iloilo Store,Visayas,910000,330\n"
    ).encode(),
    "finance/budget_2026.xlsx": _xlsx(
        {
            "Budget": [
                ["Department", "Allocated PHP", "Spent PHP"],
                ["Facilities", 450000, 412500],
                ["Logistics", 780000, 802300],
            ],
            "Notes": [["Note"], ["Logistics overrun approved by M. Reyes on 2026-09-14."]],
        }
    ),
    "ops/staffing.pptx": _pptx(
        [
            ["Staffing plan 2027"],
            ["Cebu hub hires 14 new staff in February."],
            ["Davao hub on hold until audit AUD-88 closes."],
        ]
    ),
    "ops/inspection_report.pdf": _pdf(
        [
            "Warehouse B inspection passed on 2026-08-02 under inspector code INS-55.",
            "Fire exit signage at Warehouse B must be replaced by 2026-12-15.",
        ]
    ),
    "hr/handbook.docx": _docx(
        [
            "Overtime is paid at 1.25 times the base rate.",
            "Leave requests need 5 working days notice.",
            "Employee ID format is HL-YYYY-NNNN.",
        ]
    ),
    "notes/old_q2.md": (
        "# Old Q2 notes\n\n"
        "Draft: Cebu Store revenue was 1500000 PHP. This draft was replaced by the Q3 sheet.\n"
    ).encode(),
}


def write_zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


def build_eval_corpus(path: Path) -> Path:
    return write_zip(path, EVAL_FILES)
