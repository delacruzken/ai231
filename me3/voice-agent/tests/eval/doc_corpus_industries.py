"""Multi-industry eval corpus and questions for MEX4 document QA.

Goal: the agent must answer an arbitrary question about any industry from whatever documents
are loaded. So this corpus spans 16 domains and 12 file formats, and the questions are
worded the way a person would ask, not the way the document is written (vocabulary mismatch:
"antibiotic" for amoxicillin, "last exam" for final exam, "fees" for association dues).
Tens of MB of filler with shared everyday vocabulary sit around the facts as distractors.

Each question has the same fields as ``QUESTIONS`` in doc_qa_harness.py.
"""

from __future__ import annotations

import io
import json
import random
import zipfile
from pathlib import Path
from typing import Any

from doc_corpus import _docx, _pdf, _pptx, _xlsx

_ODF_NS = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"'
)


def _odt(paragraphs: list[str]) -> bytes:
    body = "".join(f"<text:p>{p}</text:p>" for p in paragraphs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "content.xml",
            f'<?xml version="1.0"?><office:document-content {_ODF_NS}><office:body><office:text>{body}</office:text></office:body></office:document-content>',
        )
    return buf.getvalue()


def _legacy_doc(paragraphs: list[str]) -> bytes:
    """Stand-in for a binary .doc: OLE-like header and padding around 8-bit text runs."""
    out = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512 + b"Root Entry\x00" * 2 + b"\x00" * 64
    for p in paragraphs:
        out += p.encode("cp1252") + b"\r" + b"\x00\x01\x02" * 3
    return out + b"\x00" * 256


INDUSTRY_FILES: dict[str, bytes] = {
    "clinic/pediatric_protocols.docx": _docx([
        "Pediatric dosing guide. Amoxicillin: 25 mg per kg per day, divided into two doses, with a maximum of 500 mg per dose.",
        "Paracetamol: 15 mg per kg every 6 hours, no more than 4 doses in 24 hours.",
    ]),
    "legal/services_agreement.md": (
        "# Master services agreement\n\n"
        "## Term and termination\n\nEither party may terminate this agreement with 60 days written notice. "
        "Late invoices accrue a charge of 1.5% per month.\n\n## Governing law\n\nThe laws of the Philippines apply.\n"
    ).encode(),
    "legal/services_agreement_draft_v1.md": (
        "# Master services agreement (superseded draft)\n\nEither party may terminate with 30 days notice. This draft was replaced.\n"
    ).encode(),
    "bank/lending_rates.xlsx": _xlsx({
        "Rates": [
            ["Product", "APR percent", "Max term months"],
            ["Auto loan", 6.75, 60],
            ["Home loan", 5.9, 240],
            ["Personal loan", 11.5, 36],
        ]
    }),
    "farm/yields_2025.csv": (
        "Crop,Region,Yield tons per hectare\nRice,Central Luzon,4.2\nCorn,Cagayan Valley,6.8\n"
        "Sugarcane,Negros,72.5\nCassava,Mindanao,15.1\n"
    ).encode(),
    "plant/engine_assembly_spec.pdf": _pdf([
        "Cylinder head bolts are tightened to 85 Nm in three stages.",
        "Oil drain plug torque is 25 Nm. Use a new crush washer each time.",
    ]),
    "school/course_outline.pptx": _pptx([
        ["Biology 101 grading"],
        ["Midterm exam is 30 percent of the grade, the final exam is 40 percent, and projects are 30 percent."],
    ]),
    "realty/listings.html": (
        b"<html><body><h2>Unit 14B</h2><p>2 bedrooms, 68 square meters. Monthly association dues are PHP 4,200. "
        b"Turnover is scheduled for Q2 2027.</p><h2>Unit 9A</h2><p>1 bedroom, 41 square meters. Dues PHP 2,900.</p></body></html>"
    ),
    "utility/tariffs.json": json.dumps({
        "residential": {"rate_per_kwh_php": 11.85, "lifeline_discount": "20 percent for households under 100 kWh"},
        "commercial": {"rate_per_kwh_php": 9.4},
    }).encode(),
    "cargo/acceptance_rules.txt": (
        "Cargo acceptance\n\nFlight CX-118 departs at 04:35 every day. Freight must be delivered to the "
        "acceptance counter at least 3 hours before departure.\n"
    ).encode(),
    "hotel/front_desk.md": (
        "# Front desk rules\n\nCheck-in starts at 14:00 and check-out is at 11:00. A late departure costs PHP 500 per hour.\n"
    ).encode(),
    "telco/postpaid_plans.docx": _docx([
        "Postpaid 999 includes 30 GB of data and unlimited calls and texts.",
        "Data used beyond the allowance is billed at PHP 50 per GB.",
    ]),
    "site/safety_rules.rtf": (
        rb"{\rtf1\ansi Scaffolding must be inspected every 7 days and after heavy rain.\par Hard hats are mandatory on site.}"
    ),
    "retail/prices.tsv": b"Item\tUnit price PHP\nWidget\t40\nGadget\t75\n",
    "retail/promotions.odt": _odt(["Bulk promotion: orders above 100 units of one item receive a 12% discount on that item."]),
    "facility/evacuation.doc": _legacy_doc([
        "Fire evacuation procedure.",
        "Everyone gathers at the north parking lot after the alarm sounds.",
    ]),
    "ops/vendors.xml": b"<vendors><vendor><name>Apex Cold Chain</name><sla_hours>6</sla_hours></vendor></vendors>",
}


INDUSTRY_QUESTIONS: list[dict[str, Any]] = [
    {"id": "med_dose", "kind": "paraphrase", "question": "How much of the antibiotic should a child get per kilogram each day?",
     "files": ["clinic/pediatric_protocols.docx"], "facts": [["25 mg", "25 milligrams"]]},
    {"id": "legal_notice", "kind": "paraphrase", "question": "How much advance warning do we need to give to end the contract?",
     "files": ["legal/services_agreement.md"], "facts": [["60 days", "sixty days", "60-day"]], "must_not": ["30 days"]},
    {"id": "bank_car", "kind": "paraphrase", "question": "What interest do you charge for a car loan?",
     "files": ["bank/lending_rates.xlsx"], "facts": ["6.75"]},
    {"id": "farm_best", "kind": "table", "question": "Which crop gave the best harvest per hectare, excluding sugarcane?",
     "files": ["farm/yields_2025.csv"], "facts": ["Cassava", "15.1"]},
    {"id": "plant_torque", "kind": "paraphrase", "question": "How tight should the engine top bolts be?",
     "files": ["plant/engine_assembly_spec.pdf"], "facts": [["85 Nm", "85 newton", "85 Newton"]]},
    {"id": "school_final", "kind": "paraphrase", "question": "How much of the grade comes from the last exam?",
     "files": ["school/course_outline.pptx"], "facts": [["40 percent", "40%", "40 per cent", "forty percent"]]},
    {"id": "realty_dues", "kind": "paraphrase", "question": "What are the monthly fees for unit 14B?",
     "files": ["realty/listings.html"], "facts": ["4200"]},
    {"id": "utility_rate", "kind": "paraphrase", "question": "How much does electricity cost per unit for homes?",
     "files": ["utility/tariffs.json"], "facts": ["11.85"]},
    {"id": "cargo_cutoff", "kind": "paraphrase", "question": "How early do I need to drop off freight for the 4:35 flight?",
     "files": ["cargo/acceptance_rules.txt"], "facts": [["3 hours", "three hours"]]},
    {"id": "hotel_late", "kind": "paraphrase", "question": "What do you charge if guests leave after the normal departure time?",
     "files": ["hotel/front_desk.md"], "facts": ["500"]},
    {"id": "telco_overage", "kind": "paraphrase", "question": "What does extra data beyond the allowance cost on the 999 plan?",
     "files": ["telco/postpaid_plans.docx"], "facts": ["50"]},
    {"id": "site_scaffold", "kind": "paraphrase", "question": "How often must the temporary work platforms be checked?",
     "files": ["site/safety_rules.rtf"], "facts": [["7 days", "seven days", "every week", "weekly"]]},
    {"id": "legacy_assembly", "kind": "paraphrase", "question": "Where do people gather during a fire drill?",
     "files": ["facility/evacuation.doc"], "facts": [["north parking lot", "north parking"]]},
    {"id": "vendor_sla", "kind": "paraphrase", "question": "How quickly does the cold chain vendor have to respond?",
     "files": ["ops/vendors.xml"], "facts": [["6 hours", "six hours", "6-hour", "six-hour", "sla_hours: 6"]]},
    {"id": "retail_total", "kind": "multi", "question": "What is the total for 150 widgets after the bulk discount?",
     "files": ["retail/prices.tsv", "retail/promotions.odt"], "facts": [], "derived_facts": ["5280"]},
    {"id": "absent_cafeteria", "kind": "absent", "question": "What is on the cafeteria vegetarian menu this week?",
     "absent_terms": ["vegetarian"], "entity": "cafeteria", "forbidden": []},
]


def build_industry_corpus(path: Path, filler_mb: int = 12, seed: int = 11) -> Path:
    """Facts plus ``filler_mb`` of distractor text that reuses everyday vocabulary."""
    from doc_scale import Gen

    gen = Gen(seed)
    rng = random.Random(seed)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for name, data in INDUSTRY_FILES.items():
            z.writestr(name, data)
        produced, i = 0, 0
        while produced < filler_mb * 1024 * 1024:
            paras = gen.text(rng.randint(30_000, 300_000))
            body = "\n\n".join(paras).encode()
            z.writestr(f"archive/area{i % 17}/memo{i:04d}.{'md' if i % 2 else 'txt'}", body)
            produced += len(body)
            i += 1
    return path
