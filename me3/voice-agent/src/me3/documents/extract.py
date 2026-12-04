"""Text extraction per format, with provenance labels (page, slide, sheet rows, lines).

No new dependencies for text: OOXML (docx, pptx, xlsx), OpenDocument (odt, ods, odp) and EPUB
are zip packages of XML, read with the stdlib. PDF uses pypdf, which ME3 already depends on.
HTML, JSON, XML, RTF, CSV/TSV and plain text use the stdlib too. Legacy binary Office files
(.doc, .xls, .ppt) get a best-effort scan for readable text runs: words are recovered,
numbers in .xls and layout are not.

Optional media path (``MediaOptions``): sparse PDF pages and OOXML images are OCR'd /
captioned into the same labeled pieces so figures enter FTS. Backends are optional — see
``me3.documents.media``.

Each extractor returns labeled pieces ``(label, text)``; ``pack`` groups them into chunks of
roughly ``chunk_chars`` and records a location such as ``page 3`` or ``pages 2 - 3``.

Defensive limits matter at 1 GB scale: spreadsheets are streamed row by row, PDFs stop after
``max_seconds``, and every file is capped at ``max_file_chars`` of text.
"""

from __future__ import annotations

import csv
import html
import io
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Iterator

from me3.documents.media import (
    MediaOptions,
    enrich_images,
    ooxml_docx_images,
    ooxml_slide_images,
    pdf_embedded_images,
    render_pdf_page,
)

logging.getLogger("pypdf").setLevel(logging.ERROR)

TEXT_EXTS = {"txt", "text", "log", "ini", "cfg", "conf", "yaml", "yml", "rst", "tex", "toml", "properties"}
ALIASES = {"markdown": "md", "htm": "html", "xhtml": "html"}
SUPPORTED = {
    "md", "txt", "csv", "tsv", "pdf", "docx", "pptx", "xlsx",
    "html", "json", "xml", "rtf", "odt", "ods", "odp", "epub",
    "doc", "xls", "ppt",
}
LEGACY = {"doc", "xls", "ppt"}

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_DRAW = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"
_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"

MAX_SHEET_ROWS = 300_000
MAX_PACKAGE_PART_MB = 300


@dataclass
class Extracted:
    items: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def format_for(path: str) -> tuple[str | None, str | None]:
    """Return (format, skip_reason). format is None when the file is skipped."""
    ext = PurePosixPath(path).suffix.lower().lstrip(".")
    ext = ALIASES.get(ext, ext)
    if ext in TEXT_EXTS:
        return "txt", None
    if ext in SUPPORTED:
        return ext, None
    return None, f"unsupported file type .{ext or '(none)'}"


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


_OVERLAP = 150


def _cut_point(rest: str, limit: int) -> tuple[int, bool]:
    """Where to cut ``rest`` near ``limit``. Prefer a line break, then a sentence end, then a
    space. The flag says the cut is clean (between lines), so no overlap is needed."""
    floor = limit // 2
    nl = rest.rfind("\n", floor, limit)
    if nl > 0:
        return nl, True
    best = max(rest.rfind(". ", floor, limit), rest.rfind("? ", floor, limit), rest.rfind("! ", floor, limit))
    if best > 0:
        return best + 1, False
    sp = rest.rfind(" ", floor, limit)
    return (sp if sp > 0 else limit), False


def _split_long(label: str, text: str, limit: int) -> list[tuple[str, str]]:
    """Split text into pieces of at most ``limit`` characters. A mid-sentence cut overlaps the
    next piece by a short tail, so a fact that straddles the cut is whole in one of them."""
    text = text.strip()
    if len(text) <= limit:
        return [(label, text)] if text else []
    out: list[tuple[str, str]] = []
    rest = text
    while len(rest) > limit:
        cut, clean = _cut_point(rest, limit)
        out.append((label, rest[:cut].strip()))
        nxt = rest[cut:]
        if not clean and cut > _OVERLAP * 2:
            start = rest.find(" ", cut - _OVERLAP, cut)
            if start > 0:
                nxt = rest[start:]
        rest = nxt.strip()
    if rest:
        out.append((label, rest))
    return out


def _group_lines(prefix: str, lines: list[str], per_piece: int, limit: int) -> list[tuple[str, str]]:
    """Group consecutive lines into labeled pieces (``prefix a-b``)."""
    out: list[tuple[str, str]] = []
    for start in range(0, len(lines), per_piece):
        group = lines[start : start + per_piece]
        label = f"{prefix} {start + 1}-{start + len(group)}" if len(group) > 1 else f"{prefix} {start + 1}"
        out.extend(_split_long(label, "\n".join(group), limit))
    return out


# --- plain text, markdown, csv ---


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


def extract_csv(data: bytes, limit: int, rows_per_piece: int = 25, delimiter: str = ",") -> Extracted:
    res = Extracted()
    csv.field_size_limit(1 << 24)
    rows = [r for r in csv.reader(io.StringIO(_decode(data)), delimiter=delimiter) if any(c.strip() for c in r)]
    if not rows:
        res.notes.append("empty table")
        return res
    header = [h.strip() for h in rows[0]]
    body = rows[1:]
    if not body:
        res.items.append(("header only", "Columns: " + " | ".join(header)))
        return res
    head = "Columns: " + " | ".join(header)
    for start in range(0, len(body), rows_per_piece):
        group = body[start : start + rows_per_piece]
        first, last = start + 2, start + len(group) + 1  # data rows, 1-based, header is row 1
        lines = [
            " | ".join(f"{header[i] if i < len(header) and header[i] else f'col{i + 1}'}: {v.strip()}" for i, v in enumerate(r))
            for r in group
        ]
        label = f"rows {first}-{last}" if last > first else f"row {first}"
        res.items.extend(_split_long(label, head + "\n" + "\n".join(lines), limit))
    return res


# --- pdf ---


def extract_pdf(
    data: bytes,
    limit: int,
    max_seconds: float = 120.0,
    media: MediaOptions | None = None,
) -> Extracted:
    from pypdf import PdfReader

    res = Extracted()
    opts = media or MediaOptions(enabled=False)
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:  # noqa: BLE001
            pass
        if reader.is_encrypted:
            res.notes.append("encrypted pdf skipped")
            return res
    t0 = time.monotonic()
    empty = failed = media_hits = 0
    total = len(reader.pages)
    budget = [opts.max_images_per_file]
    for i, page in enumerate(reader.pages, 1):
        if time.monotonic() - t0 > max_seconds:
            res.notes.append(f"pdf stopped after {max_seconds:.0f}s at page {i - 1} of {total}")
            break
        try:
            text = (page.extract_text() or "").strip()
        except Exception:  # noqa: BLE001 - one bad page must not lose the document
            failed += 1
            continue
        if text:
            res.items.extend(_split_long(f"page {i}", text, limit))
        sparse = len(re.findall(r"[A-Za-z0-9]", text)) < opts.min_page_chars
        # Text-rich pages can still hide captions/callouts inside figures (e.g. a
        # labeled callout box under a photo). Run media only when the page is
        # sparse/scanned or names a FIGURE — one page render covers the photo +
        # callout without OCR'ing every embedded XObject separately.
        has_figure_ref = bool(re.search(r"\b(?:FIGURE|Figure|Fig\.?)\s*\d", text or ""))
        if not opts.enabled:
            if not text:
                empty += 1
            continue
        if not (sparse or has_figure_ref):
            if not text:
                empty += 1
            continue
        labeled: list[tuple[str, bytes]] = []
        rendered = render_pdf_page(data, i - 1, scale=1.25)
        if rendered:
            labeled.append((f"page {i} (ocr)", rendered))
        else:
            # Render unavailable: fall back to embedded images on this page only.
            for j, raw in enumerate(pdf_embedded_images(page), 1):
                labeled.append((f"page {i} figure {j}", raw))
        if not labeled:
            if not text:
                empty += 1
            continue
        before = len(res.items)
        res.items.extend(enrich_images(labeled, opts, notes=res.notes, budget=budget))
        if len(res.items) > before:
            media_hits += 1
        elif not text:
            empty += 1
    if empty:
        res.notes.append(
            f"{empty} page(s) had no extractable text"
            + (" after OCR/caption attempt" if opts.enabled else " (enable media OCR for scans)")
        )
    if media_hits:
        res.notes.append(f"{media_hits} page(s) gained text from OCR/figures")
    if failed:
        res.notes.append(f"{failed} page(s) could not be read")
    return res


# --- OOXML ---


def _xml(data: bytes) -> ET.Element:
    return ET.fromstring(data)


def _part(z: zipfile.ZipFile, name: str) -> bytes:
    if z.getinfo(name).file_size > MAX_PACKAGE_PART_MB * 1024 * 1024:
        raise ValueError(f"{name} is larger than {MAX_PACKAGE_PART_MB} MB")
    return z.read(name)


def extract_docx(data: bytes, limit: int, media: MediaOptions | None = None) -> Extracted:
    res = Extracted()
    opts = media or MediaOptions(enabled=False)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = _xml(_part(z, "word/document.xml"))
    paras = []
    for p in root.iter(f"{_W}p"):
        text = "".join(t.text or "" for t in p.iter(f"{_W}t")).strip()
        if text:
            paras.append(text)
    res.items.extend(_group_lines("paragraphs", paras, 12, limit))
    if opts.enabled:
        budget = [opts.max_images_per_file]
        figs = enrich_images(ooxml_docx_images(data), opts, notes=res.notes, budget=budget)
        if figs:
            res.items.extend(figs)
            res.notes.append(f"{len(figs)} document figure(s) transcribed")
    return res


def extract_pptx(data: bytes, limit: int, media: MediaOptions | None = None) -> Extracted:
    res = Extracted()
    opts = media or MediaOptions(enabled=False)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        def _num(n: str) -> int:
            return int(re.search(r"(\d+)\.xml$", n).group(1))  # type: ignore[union-attr]

        slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=_num)
        notes = {_num(n): n for n in z.namelist() if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n)}
        for name in slides:
            num = _num(name)
            parts = [name] + ([notes[num]] if num in notes else [])
            texts = []
            for part in parts:
                root = _xml(_part(z, part))
                paras = ["".join(t.text or "" for t in p.iter(f"{_A}t")).strip() for p in root.iter(f"{_A}p")]
                texts.append("\n".join(p for p in paras if p))
            text = "\n".join(t for t in texts if t)
            if text:
                res.items.extend(_split_long(f"slide {num}", text, limit))
    if opts.enabled:
        budget = [opts.max_images_per_file]
        figs = enrich_images(ooxml_slide_images(data), opts, notes=res.notes, budget=budget)
        if figs:
            res.items.extend(figs)
            res.notes.append(f"{len(figs)} slide figure(s) transcribed")
    return res


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref or "")
    n = 0
    for ch in (letters.group(0) if letters else ""):
        n = n * 26 + (ord(ch) - 64)
    return n


def _sheet_pieces(
    name: str,
    rows: Iterator[tuple[int, dict[int, str]]],
    limit: int,
    rows_per_piece: int,
    notes: list[str],
) -> list[tuple[str, str]]:
    """Header-aware row pieces for one sheet. The first non-empty row is the header."""
    items: list[tuple[str, str]] = []
    header: list[str] | None = None
    group: list[tuple[int, dict[int, str]]] = []
    count = 0

    def flush() -> None:
        if not group:
            return
        first, last = group[0][0], group[-1][0]
        lines = []
        for rnum, cells in group:
            parts = []
            for ci in sorted(cells):
                key = header[ci - 1] if header and ci - 1 < len(header) and header[ci - 1] else f"col{ci}"
                parts.append(f"{key}: {cells[ci]}")
            lines.append(f"row {rnum}: " + " | ".join(parts))
        items.extend(_split_long(f"sheet '{name}' rows {first}-{last}", "\n".join(lines), limit))
        group.clear()

    for rnum, cells in rows:
        count += 1
        if count > MAX_SHEET_ROWS:
            notes.append(f"sheet '{name}' truncated at {MAX_SHEET_ROWS} rows")
            break
        if header is None:
            header = [cells.get(i, "") for i in range(1, max(cells) + 1)]
            continue
        group.append((rnum, cells))
        if len(group) >= rows_per_piece:
            flush()
    flush()
    return items


def _xlsx_rows(z: zipfile.ZipFile, target: str, shared: list[str]) -> Iterator[tuple[int, dict[int, str]]]:
    """Stream a worksheet row by row so a huge sheet never sits in memory as a tree."""
    with z.open(target) as fh:
        for _event, el in ET.iterparse(fh, events=("end",)):
            if el.tag != f"{_S}row":
                continue
            rnum = int(el.get("r") or 0)
            cells: dict[int, str] = {}
            for c in el.iter(f"{_S}c"):
                kind = c.get("t")
                if kind == "s":
                    v = c.find(f"{_S}v")
                    idx = int(v.text) if v is not None and v.text and v.text.isdigit() else -1
                    val = shared[idx] if 0 <= idx < len(shared) else ""
                elif kind == "inlineStr":
                    val = "".join(t.text or "" for t in c.iter(f"{_S}t"))
                else:
                    v = c.find(f"{_S}v")
                    val = (v.text or "") if v is not None else ""
                val = val.strip()
                if val:
                    cells[_col_index(c.get("r") or "")] = val
            el.clear()
            if cells:
                yield rnum, cells


def extract_xlsx(data: bytes, limit: int, rows_per_piece: int = 25) -> Extracted:
    res = Extracted()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for _e, el in ET.iterparse(z.open("xl/sharedStrings.xml"), events=("end",)):
                if el.tag == f"{_S}si":
                    shared.append("".join(t.text or "" for t in el.iter(f"{_S}t")))
                    el.clear()
        wb = _xml(z.read("xl/workbook.xml"))
        rels = _xml(z.read("xl/_rels/workbook.xml.rels"))
        targets = {r.get("Id"): r.get("Target", "") for r in rels.iter(f"{_PKG_REL}Relationship")}
        for sheet in wb.iter(f"{_S}sheet"):
            name = sheet.get("name") or "sheet"
            target = targets.get(sheet.get(f"{_R}id") or "", "").lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            if target not in z.namelist():
                res.notes.append(f"sheet '{name}' missing in package")
                continue
            res.items.extend(_sheet_pieces(name, _xlsx_rows(z, target, shared), limit, rows_per_piece, res.notes))
    return res


# --- OpenDocument and EPUB ---


def _odf_text(el: ET.Element) -> str:
    return "".join(el.itertext()).strip()


def extract_odf(fmt: str, data: bytes, limit: int, rows_per_piece: int = 25) -> Extracted:
    res = Extracted()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = _xml(_part(z, "content.xml"))
    if fmt == "odt":
        paras = [t for t in (_odf_text(p) for p in root.iter() if p.tag in (f"{_TEXT}p", f"{_TEXT}h")) if t]
        res.items.extend(_group_lines("paragraphs", paras, 12, limit))
    elif fmt == "odp":
        for n, page in enumerate(root.iter(f"{_DRAW}page"), 1):
            paras = [t for t in (_odf_text(p) for p in page.iter() if p.tag in (f"{_TEXT}p", f"{_TEXT}h")) if t]
            if paras:
                res.items.extend(_split_long(f"slide {n}", "\n".join(paras), limit))
    else:  # ods
        for table in root.iter(f"{_TABLE}table"):
            name = table.get(f"{_TABLE}name") or "sheet"

            def rows(table: ET.Element = table) -> Iterator[tuple[int, dict[int, str]]]:
                rnum = 0
                for row in table.iter(f"{_TABLE}table-row"):
                    repeat = min(int(row.get(f"{_TABLE}number-rows-repeated") or 1), 50)
                    cells: dict[int, str] = {}
                    col = 0
                    for cell in row:
                        if cell.tag not in (f"{_TABLE}table-cell", f"{_TABLE}covered-table-cell"):
                            continue
                        crep = min(int(cell.get(f"{_TABLE}number-columns-repeated") or 1), 50)
                        val = _odf_text(cell) or cell.get(f"{_OFFICE}value") or ""
                        for _ in range(crep):
                            col += 1
                            if val:
                                cells[col] = val
                    for _ in range(repeat):
                        rnum += 1
                        if cells:
                            yield rnum, dict(cells)

            res.items.extend(_sheet_pieces(name, rows(), limit, rows_per_piece, res.notes))
    return res


class _TextHTML(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "article", "pre", "blockquote"}
    _SKIP = {"script", "style", "noscript", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._buf: list[str] = []
        self._skip = 0

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        if text:
            self.lines.append(text)
        self._buf = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self._SKIP:
            self._skip += 1
        elif tag in self._BLOCK:
            self._flush()
        elif tag in ("td", "th"):
            self._buf.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self._BLOCK:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._buf.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def _html_lines(text: str) -> list[str]:
    parser = _TextHTML()
    parser.feed(text)
    parser.close()
    return parser.lines


def extract_html(data: bytes, limit: int) -> Extracted:
    res = Extracted()
    res.items.extend(_group_lines("part", _html_lines(_decode(data)), 10, limit))
    return res


def extract_epub(data: bytes, limit: int) -> Extracted:
    res = Extracted()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = sorted(n for n in z.namelist() if n.lower().endswith((".xhtml", ".html", ".htm")))
        for n, name in enumerate(names, 1):
            lines = _html_lines(_decode(_part(z, name)))
            if lines:
                res.items.extend(_group_lines(f"chapter {n} part", lines, 10, limit))
    return res


# --- json, xml, rtf ---


def _flatten_json(value: object, path: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _flatten_json(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _flatten_json(v, f"{path}[{i}]")
    elif value is not None and str(value).strip():
        yield f"{path}: {value}"


def extract_json(data: bytes, limit: int) -> Extracted:
    text = _decode(data)
    try:
        lines = list(_flatten_json(json.loads(text)))
    except ValueError:
        return extract_markdown_text(data, limit)  # JSON lines or broken JSON: read as text
    res = Extracted()
    res.items.extend(_group_lines("entries", lines, 20, limit))
    return res


def extract_xml(data: bytes, limit: int) -> Extracted:
    res = Extracted()
    lines: list[str] = []
    try:
        for _e, el in ET.iterparse(io.BytesIO(data), events=("end",)):
            text = (el.text or "").strip()
            if text:
                tag = el.tag.rsplit("}", 1)[-1]
                lines.append(f"{tag}: {text}")
            el.clear()
    except ET.ParseError:
        lines = _html_lines(_decode(data))
    res.items.extend(_group_lines("entries", lines, 20, limit))
    return res


_RTF_SKIP = re.compile(r"\{\\\*[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|\{\\(?:fonttbl|colortbl|stylesheet|info)(?:[^{}]|\{[^{}]*\})*\}", re.S)


def extract_rtf(data: bytes, limit: int) -> Extracted:
    text = _decode(data)
    text = _RTF_SKIP.sub("", text)
    text = re.sub(r"\\par[d]?\b", "\n", text)
    text = re.sub(r"\\(?:tab|cell)\b", "\t", text)
    text = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1252", "replace"), text)
    text = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) % 65536), text)
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", text)
    text = re.sub(r"[{}]", "", text).replace("\\\\", "\\")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    res = Extracted()
    res.items.extend(_group_lines("part", lines, 12, limit))
    return res


# --- legacy binary Office (best effort) ---

_RUN_8BIT = re.compile(rb"[\x20-\x7e\xa0-\xff\t]{4,}")
_RUN_16LE = re.compile(rb"(?:[\x20-\x7e\xa0-\xff]\x00){4,}")


def extract_legacy_scan(data: bytes, limit: int) -> Extracted:
    """Readable text runs from a legacy .doc/.xls/.ppt. Words are recovered; numbers in .xls
    and all layout are not. Good enough to find a passage, not to quote a table."""
    res = Extracted()
    runs: list[tuple[int, str]] = []
    for m in _RUN_16LE.finditer(data):
        runs.append((m.start(), m.group().decode("utf-16le", "replace")))
    for m in _RUN_8BIT.finditer(data):
        runs.append((m.start(), m.group().decode("cp1252", "replace")))
    runs.sort()
    lines: list[str] = []
    seen_prev = ""
    for _pos, run in runs:
        run = run.strip()
        letters = sum(c.isalpha() for c in run)
        if len(run) < 4 or letters / len(run) < 0.5 or run == seen_prev:
            continue
        if run.lower() in {"root entry", "summaryinformation", "documentsummaryinformation", "worddocument", "microsoft word", "times new roman", "arial", "calibri"}:
            continue
        lines.append(run)
        seen_prev = run
    res.items.extend(_group_lines("text", lines, 15, limit))
    res.notes.append("legacy binary format: best-effort text scan (numbers in .xls and layout are lost)")
    return res


def extract(
    fmt: str,
    data: bytes,
    *,
    chunk_chars: int,
    max_seconds: float = 120.0,
    max_file_chars: int = 40_000_000,
    media: MediaOptions | dict | None = None,
) -> Extracted:
    opts = media if isinstance(media, MediaOptions) else MediaOptions.from_dict(media)
    if fmt in ("md", "txt"):
        res = extract_markdown_text(data, chunk_chars)
    elif fmt == "csv":
        res = extract_csv(data, chunk_chars)
    elif fmt == "tsv":
        res = extract_csv(data, chunk_chars, delimiter="\t")
    elif fmt == "pdf":
        res = extract_pdf(data, chunk_chars, max_seconds, media=opts)
    elif fmt == "docx":
        res = extract_docx(data, chunk_chars, media=opts)
    elif fmt == "pptx":
        res = extract_pptx(data, chunk_chars, media=opts)
    elif fmt == "xlsx":
        res = extract_xlsx(data, chunk_chars)
    elif fmt in ("odt", "ods", "odp"):
        res = extract_odf(fmt, data, chunk_chars)
    elif fmt == "epub":
        res = extract_epub(data, chunk_chars)
    elif fmt == "html":
        res = extract_html(data, chunk_chars)
    elif fmt == "json":
        res = extract_json(data, chunk_chars)
    elif fmt == "xml":
        res = extract_xml(data, chunk_chars)
    elif fmt == "rtf":
        res = extract_rtf(data, chunk_chars)
    elif fmt in LEGACY:
        res = extract_legacy_scan(data, chunk_chars)
    else:
        raise ValueError(f"unsupported format: {fmt}")
    total = 0
    for i, (_label, text) in enumerate(res.items):
        total += len(text)
        if total > max_file_chars:
            res.items = res.items[:i]
            res.notes.append(f"text capped at {max_file_chars // 1_000_000}M characters")
            break
    return res


def pack(
    items: list[tuple[str, str]],
    chunk_chars: int,
    *,
    overlap_chars: int = 240,
) -> list[tuple[str, str]]:
    """Group consecutive labeled pieces into chunks up to ``chunk_chars``.

    Returns (location, text) pairs. A chunk spanning several labels gets a range label.
    ``overlap_chars`` carries the tail of each chunk into the next so entity titles
    (branch headers, course codes) stay visible beside the following detail rows.
    """
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    labels: list[str] = []
    size = 0
    overlap_chars = max(0, int(overlap_chars))

    def flush() -> None:
        if not buf:
            return
        loc = labels[0] if len(set(labels)) == 1 else f"{labels[0]} to {labels[-1]}"
        out.append((loc, "\n".join(buf)))

    def _overlap_prefix() -> tuple[list[str], list[str], int]:
        if overlap_chars <= 0 or not buf:
            return [], [], 0
        # Last piece alone may exceed the budget — keep only its tail.
        if len(buf[-1]) >= overlap_chars:
            return [buf[-1][-overlap_chars:]], [labels[-1]], overlap_chars
        keep_b: list[str] = []
        keep_l: list[str] = []
        keep_s = 0
        for lab, piece in zip(reversed(labels), reversed(buf)):
            if keep_s + len(piece) > overlap_chars and keep_b:
                break
            keep_b.insert(0, piece)
            keep_l.insert(0, lab)
            keep_s += len(piece) + 1
        return keep_b, keep_l, keep_s

    for label, text in items:
        if buf and size + len(text) > chunk_chars:
            flush()
            buf, labels, size = _overlap_prefix()
        buf.append(text)
        labels.append(label)
        size += len(text) + 1
    flush()
    return out
