"""Text extraction per format, with provenance labels (page, slide, sheet rows, lines).

No new dependencies: docx, pptx and xlsx are zip packages of XML, so they are read with
the stdlib (zipfile + ElementTree). PDF uses pypdf, which ME3 already depends on.

Each extractor returns labeled pieces ``(label, text)``; ``pack`` groups them into
chunks of roughly ``chunk_chars`` and records a location such as ``page 3`` or
``pages 2 - 3``. Legacy binary Office formats (.doc, .xls, .ppt) are not supported
and are reported as skipped.
"""

from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import PurePosixPath

SUPPORTED = {"md", "txt", "csv", "pdf", "docx", "pptx", "xlsx"}
LEGACY = {"doc": "docx", "xls": "xlsx", "ppt": "pptx"}

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


@dataclass
class Extracted:
    items: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def format_for(path: str) -> tuple[str | None, str | None]:
    """Return (format, skip_reason). format is None when the file is skipped."""
    ext = PurePosixPath(path).suffix.lower().lstrip(".")
    if ext == "markdown":
        ext = "md"
    if ext in SUPPORTED:
        return ext, None
    if ext in LEGACY:
        return None, f"legacy binary format .{ext}; save as .{LEGACY[ext]} to include it"
    return None, f"unsupported file type .{ext or '(none)'}"


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _split_long(label: str, text: str, limit: int) -> list[tuple[str, str]]:
    text = text.strip()
    if len(text) <= limit:
        return [(label, text)] if text else []
    out: list[tuple[str, str]] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind(" ", 0, limit)
        cut = cut if cut > limit // 2 else limit
        out.append((label, rest[:cut].strip()))
        rest = rest[cut:].strip()
    if rest:
        out.append((label, rest))
    return out


def extract_markdown_text(data: bytes, limit: int) -> Extracted:
    """Paragraph blocks (blank-line separated) with line numbers as labels."""
    lines = _decode(data).splitlines()
    res = Extracted()
    block: list[str] = []
    start = 1
    for no, line in enumerate(lines, 1):
        if line.strip():
            if not block:
                start = no
            block.append(line.rstrip())
        elif block:
            res.items.extend(_split_long(f"lines {start}-{no - 1}" if no - 1 > start else f"line {start}", "\n".join(block), limit))
            block = []
    if block:
        end = len(lines)
        res.items.extend(_split_long(f"lines {start}-{end}" if end > start else f"line {start}", "\n".join(block), limit))
    return res


def extract_csv(data: bytes, limit: int, rows_per_piece: int = 25) -> Extracted:
    res = Extracted()
    rows = list(csv.reader(io.StringIO(_decode(data))))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        res.notes.append("empty csv")
        return res
    header = [h.strip() for h in rows[0]]
    body = rows[1:]
    if not body:
        res.items.append(("header only", "Columns: " + " | ".join(header)))
        return res
    for start in range(0, len(body), rows_per_piece):
        group = body[start : start + rows_per_piece]
        first, last = start + 2, start + len(group) + 1  # data rows, 1-based, header is row 1
        lines = [
            " | ".join(f"{header[i] if i < len(header) and header[i] else f'col{i + 1}'}: {v.strip()}" for i, v in enumerate(r))
            for r in group
        ]
        text = "Columns: " + " | ".join(header) + "\n" + "\n".join(lines)
        label = f"rows {first}-{last}" if last > first else f"row {first}"
        res.items.extend(_split_long(label, text, limit))
    return res


def extract_pdf(data: bytes, limit: int) -> Extracted:
    from pypdf import PdfReader

    res = Extracted()
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        res.notes.append("encrypted pdf skipped")
        return res
    empty = 0
    for i, page in enumerate(reader.pages, 1):
        text = (page.extract_text() or "").strip()
        if not text:
            empty += 1
            continue
        res.items.extend(_split_long(f"page {i}", text, limit))
    if empty:
        res.notes.append(f"{empty} page(s) had no extractable text (scanned images are not OCRed)")
    return res


def _xml(data: bytes) -> ET.Element:
    return ET.fromstring(data)


def extract_docx(data: bytes, limit: int) -> Extracted:
    import zipfile

    res = Extracted()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = _xml(z.read("word/document.xml"))
    paras = []
    for p in root.iter(f"{_W}p"):
        text = "".join(t.text or "" for t in p.iter(f"{_W}t")).strip()
        if text:
            paras.append(text)
    for start in range(0, len(paras), 12):
        group = paras[start : start + 12]
        label = f"paragraphs {start + 1}-{start + len(group)}"
        res.items.extend(_split_long(label, "\n".join(group), limit))
    return res


def extract_pptx(data: bytes, limit: int) -> Extracted:
    import zipfile

    res = Extracted()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        names.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))  # type: ignore[union-attr]
        for name in names:
            num = int(re.search(r"(\d+)\.xml$", name).group(1))  # type: ignore[union-attr]
            root = _xml(z.read(name))
            paras = ["".join(t.text or "" for t in p.iter(f"{_A}t")).strip() for p in root.iter(f"{_A}p")]
            text = "\n".join(p for p in paras if p)
            if text:
                res.items.extend(_split_long(f"slide {num}", text, limit))
    return res


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref or "")
    n = 0
    for ch in (letters.group(0) if letters else ""):
        n = n * 26 + (ord(ch) - 64)
    return n


def extract_xlsx(data: bytes, limit: int, rows_per_piece: int = 25) -> Extracted:
    import zipfile

    res = Extracted()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            sroot = _xml(z.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter(f"{_S}t")) for si in sroot.iter(f"{_S}si")]
        wb = _xml(z.read("xl/workbook.xml"))
        rels = _xml(z.read("xl/_rels/workbook.xml.rels"))
        targets = {r.get("Id"): r.get("Target", "") for r in rels.iter(f"{_PKG_REL}Relationship")}
        for sheet in wb.iter(f"{_S}sheet"):
            name = sheet.get("name") or "sheet"
            target = targets.get(sheet.get(f"{_R}id") or "", "")
            target = target.lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            if target not in z.namelist():
                res.notes.append(f"sheet '{name}' missing in package")
                continue
            root = _xml(z.read(target))
            rows: list[tuple[int, dict[int, str]]] = []
            for row in root.iter(f"{_S}row"):
                rnum = int(row.get("r") or len(rows) + 1)
                cells: dict[int, str] = {}
                for c in row.iter(f"{_S}c"):
                    kind = c.get("t")
                    if kind == "s":
                        v = c.find(f"{_S}v")
                        idx = int(v.text) if v is not None and v.text else -1
                        val = shared[idx] if 0 <= idx < len(shared) else ""
                    elif kind == "inlineStr":
                        val = "".join(t.text or "" for t in c.iter(f"{_S}t"))
                    else:
                        v = c.find(f"{_S}v")
                        val = (v.text or "") if v is not None else ""
                    val = val.strip()
                    if val:
                        cells[_col_index(c.get("r") or "")] = val
                if cells:
                    rows.append((rnum, cells))
            if not rows:
                continue
            header_cells = rows[0][1]
            header = [header_cells.get(i, "") for i in range(1, max(header_cells) + 1)] if header_cells else []
            body = rows[1:] if header else rows
            if not header:
                header = []
            for start in range(0, len(body), rows_per_piece):
                group = body[start : start + rows_per_piece]
                first, last = group[0][0], group[-1][0]
                lines = []
                for rnum, cells in group:
                    parts = []
                    for ci in sorted(cells):
                        key = header[ci - 1] if header and ci - 1 < len(header) and header[ci - 1] else f"col{ci}"
                        parts.append(f"{key}: {cells[ci]}")
                    lines.append(f"row {rnum}: " + " | ".join(parts))
                label = f"sheet '{name}' rows {first}-{last}"
                res.items.extend(_split_long(label, "\n".join(lines), limit))
    return res


def extract(fmt: str, data: bytes, *, chunk_chars: int) -> Extracted:
    if fmt in ("md", "txt"):
        return extract_markdown_text(data, chunk_chars)
    if fmt == "csv":
        return extract_csv(data, chunk_chars)
    if fmt == "pdf":
        return extract_pdf(data, chunk_chars)
    if fmt == "docx":
        return extract_docx(data, chunk_chars)
    if fmt == "pptx":
        return extract_pptx(data, chunk_chars)
    if fmt == "xlsx":
        return extract_xlsx(data, chunk_chars)
    raise ValueError(f"unsupported format: {fmt}")


def pack(items: list[tuple[str, str]], chunk_chars: int) -> list[tuple[str, str]]:
    """Group consecutive labeled pieces into chunks up to ``chunk_chars``.

    Returns (location, text) pairs. A chunk spanning several labels gets a range label.
    """
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    labels: list[str] = []
    size = 0

    def flush() -> None:
        if not buf:
            return
        loc = labels[0] if len(set(labels)) == 1 else f"{labels[0]} to {labels[-1]}"
        out.append((loc, "\n".join(buf)))

    for label, text in items:
        if buf and size + len(text) > chunk_chars:
            flush()
            buf, labels, size = [], [], 0
        buf.append(text)
        labels.append(label)
        size += len(text) + 1
    flush()
    return out
