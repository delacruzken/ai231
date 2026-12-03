"""OCR and figure captions for document ingest (PDF pages, PPTX/DOCX images).

Text extractors keep selectable text. This module adds image-derived text so
scanned pages and charts can enter the same FTS chunks.

Backends are optional and selected at runtime:

- **OCR:** ``rapidocr`` (pip), ``tesseract`` (system + pytesseract), or ``anthropic``
- **Caption:** ``anthropic`` vision (labels + short description)
- **PDF render:** ``pypdfium2`` when a sparse page has no embeddable images

When no backend is available, extractors note it and behave as before.
"""

from __future__ import annotations

import base64
import io
import logging
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree as ET

logger = logging.getLogger("me3.documents.media")

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff", ".bmp"}


@dataclass(frozen=True)
class MediaOptions:
    """Per-file media extraction knobs (pickle-friendly for process workers)."""

    enabled: bool = True
    ocr: bool = True
    caption: bool = True
    ocr_backend: str = "auto"  # auto | rapidocr | tesseract | anthropic | off
    caption_backend: str = "auto"  # auto | anthropic | off
    min_page_chars: int = 40
    max_images_per_file: int = 40
    max_image_bytes: int = 1_200_000
    max_side_px: int = 1024
    vision_concurrency: int = 3
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-haiku-4-5"

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "ocr": self.ocr,
            "caption": self.caption,
            "ocr_backend": self.ocr_backend,
            "caption_backend": self.caption_backend,
            "min_page_chars": self.min_page_chars,
            "max_images_per_file": self.max_images_per_file,
            "max_image_bytes": self.max_image_bytes,
            "max_side_px": self.max_side_px,
            "vision_concurrency": self.vision_concurrency,
            "anthropic_api_key": self.anthropic_api_key,
            "anthropic_model": self.anthropic_model,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> MediaOptions:
        if not data:
            return cls(enabled=False)
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})

    @classmethod
    def from_documents_config(
        cls,
        cfg: Any,
        *,
        anthropic_api_key: str = "",
        anthropic_model: str = "claude-haiku-4-5",
    ) -> MediaOptions:
        return cls(
            enabled=bool(getattr(cfg, "media_enabled", True)),
            ocr=bool(getattr(cfg, "media_ocr", True)),
            caption=bool(getattr(cfg, "media_caption", True)),
            ocr_backend=str(getattr(cfg, "media_ocr_backend", "anthropic") or "anthropic"),
            caption_backend=str(getattr(cfg, "media_caption_backend", "anthropic") or "anthropic"),
            min_page_chars=int(getattr(cfg, "media_min_page_chars", 40)),
            max_images_per_file=int(getattr(cfg, "media_max_images_per_file", 40)),
            max_image_bytes=int(getattr(cfg, "media_max_image_bytes", 1_200_000)),
            max_side_px=int(getattr(cfg, "media_max_side_px", 1024)),
            vision_concurrency=max(1, int(getattr(cfg, "media_vision_concurrency", 3) or 1)),
            anthropic_api_key=(anthropic_api_key or "").strip(),
            anthropic_model=anthropic_model or "claude-haiku-4-5",
        )


def _shrink_png(image_bytes: bytes, max_side: int, max_bytes: int) -> tuple[bytes, str]:
    """Return an image fit to max_side / max_bytes (JPEG preferred when large)."""
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001
        return image_bytes[:max_bytes], _guess_mime(image_bytes)

    try:
        img = Image.open(io.BytesIO(image_bytes))
        img.load()
    except Exception:  # noqa: BLE001
        return image_bytes[:max_bytes], _guess_mime(image_bytes)

    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")
    w, h = img.size
    scale = min(1.0, float(max_side) / max(w, h, 1))
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

    # Prefer compact JPEG for vision uploads; fall back to PNG only when tiny.
    for quality in (72, 60, 45):
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=quality, optimize=True)
        data = out.getvalue()
        if len(data) <= max_bytes:
            return data, "image/jpeg"
    # Still too big: shrink dimensions further once.
    img = img.resize((max(1, img.width // 2), max(1, img.height // 2)), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=45, optimize=True)
    return out.getvalue()[:max_bytes], "image/jpeg"


def _guess_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _ocr_rapidocr(image_bytes: bytes) -> str | None:
    try:
        from rapidocr_onnxruntime import RapidOCR
    except Exception:  # noqa: BLE001
        return None
    try:
        engine = RapidOCR()
        result, _ = engine(image_bytes)
    except Exception:  # noqa: BLE001
        logger.exception("rapidocr failed")
        return None
    if not result:
        return ""
    lines = [str(row[1]).strip() for row in result if len(row) > 1 and str(row[1]).strip()]
    return "\n".join(lines)


def _ocr_tesseract(image_bytes: bytes) -> str | None:
    try:
        import pytesseract
        from PIL import Image
    except Exception:  # noqa: BLE001
        return None
    try:
        img = Image.open(io.BytesIO(image_bytes))
        text = pytesseract.image_to_string(img) or ""
        return text.strip()
    except Exception:  # noqa: BLE001
        logger.exception("tesseract OCR failed")
        return None


def _anthropic_vision(image_bytes: bytes, mime: str, prompt: str, opts: MediaOptions) -> str | None:
    key = (opts.anthropic_api_key or "").strip()
    if not key:
        return None
    try:
        import anthropic
    except Exception:  # noqa: BLE001
        return None
    if "add one short sentence" in prompt and "callout" in prompt:
        kind = "combined"
    elif "Transcribe every readable word" in prompt:
        kind = "ocr"
    else:
        kind = "caption"
    logger.info(
        "media anthropic vision start kind=%s model=%s bytes=%d mime=%s",
        kind,
        opts.anthropic_model,
        len(image_bytes),
        mime,
    )
    b64 = base64.standard_b64encode(image_bytes).decode("ascii")
    try:
        client = anthropic.Anthropic(api_key=key)
        resp = client.messages.create(
            model=opts.anthropic_model,
            max_tokens=800,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": mime, "data": b64},
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        )
    except Exception:  # noqa: BLE001
        logger.exception("anthropic vision failed")
        return None
    parts = []
    for block in resp.content:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    out = "\n".join(parts).strip()
    logger.info("media anthropic vision done kind=%s chars=%d", kind, len(out))
    return out


_OCR_PROMPT = (
    "Transcribe every readable word, number, and label in this image exactly. "
    "Preserve reading order. If there is no readable text, reply with exactly EMPTY."
)
_CAPTION_PROMPT = (
    "This is a figure from a document. Transcribe every axis label, legend, number, "
    "and annotation. Then add one short sentence describing what the figure shows. "
    "Plain text only — no markdown."
)
# One Anthropic round-trip when both OCR and caption would otherwise run.
_COMBINED_PROMPT = (
    "This is a page or figure from a document. Transcribe every readable word, number, "
    "label, caption, and callout in reading order. If there is little or no text, add one "
    "short sentence describing what the image shows. Plain text only — no markdown. "
    "If the image is blank, reply with exactly EMPTY."
)


def ocr_image(image_bytes: bytes, opts: MediaOptions) -> str:
    if not opts.ocr or not image_bytes:
        return ""
    data, mime = _shrink_png(image_bytes, opts.max_side_px, opts.max_image_bytes)
    order = _backend_order(opts.ocr_backend, kind="ocr", has_anthropic=bool(opts.anthropic_api_key))
    for name in order:
        if name == "rapidocr":
            text = _ocr_rapidocr(data)
        elif name == "tesseract":
            text = _ocr_tesseract(data)
        elif name == "anthropic":
            text = _anthropic_vision(data, mime, _OCR_PROMPT, opts)
        else:
            continue
        if text is None:
            logger.info("media ocr backend=%s unavailable/failed; trying next", name)
            continue
        cleaned = text.strip()
        if cleaned.upper() == "EMPTY":
            logger.info("media ocr backend=%s result=EMPTY", name)
            return ""
        logger.info("media ocr backend=%s chars=%d", name, len(cleaned))
        return cleaned
    return ""


def caption_image(image_bytes: bytes, opts: MediaOptions) -> str:
    if not opts.caption or not image_bytes:
        return ""
    data, mime = _shrink_png(image_bytes, opts.max_side_px, opts.max_image_bytes)
    order = _backend_order(opts.caption_backend, kind="caption", has_anthropic=bool(opts.anthropic_api_key))
    for name in order:
        if name == "anthropic":
            text = _anthropic_vision(data, mime, _CAPTION_PROMPT, opts)
        else:
            continue
        if text is None:
            continue
        return text.strip()
    return ""


def describe_image(image_bytes: bytes, opts: MediaOptions) -> str:
    """One vision pass when possible; otherwise OCR then optional caption."""
    if not opts.enabled or not image_bytes:
        return ""
    has_key = bool(opts.anthropic_api_key)
    # Explicit Anthropic OCR+caption → one combined call (no EMPTY OCR then caption retry).
    ocr_spec = (opts.ocr_backend or "").strip().lower()
    cap_spec = (opts.caption_backend or "").strip().lower()
    if (
        opts.ocr
        and opts.caption
        and has_key
        and ocr_spec == "anthropic"
        and cap_spec in ("anthropic", "auto")
    ):
        data, mime = _shrink_png(image_bytes, opts.max_side_px, opts.max_image_bytes)
        text = _anthropic_vision(data, mime, _COMBINED_PROMPT, opts) or ""
        cleaned = text.strip()
        if cleaned.upper() == "EMPTY":
            return ""
        logger.info("media combined vision chars=%d upload_bytes=%d", len(cleaned), len(data))
        return cleaned

    text = ocr_image(image_bytes, opts)
    alnum = len(re.findall(r"[A-Za-z0-9]", text))
    # Enough OCR to search on — skip a second vision round. Thin/noisy OCR still gets a caption.
    if alnum >= 8:
        return text
    caption = caption_image(image_bytes, opts)
    if caption and text:
        return f"{text}\n{caption}".strip()
    return caption or text


def _backend_order(spec: str, *, kind: str, has_anthropic: bool) -> list[str]:
    s = (spec or "auto").strip().lower()
    if s in ("", "off", "none", "false"):
        return []
    if s != "auto":
        return [s]
    if kind == "ocr":
        order = ["rapidocr", "tesseract"]
        if has_anthropic:
            order.append("anthropic")
        return order
    return ["anthropic"] if has_anthropic else []


def _backend_importable(name: str) -> bool:
    if name == "rapidocr":
        try:
            import rapidocr_onnxruntime  # noqa: F401

            return True
        except Exception:  # noqa: BLE001
            return False
    if name == "tesseract":
        try:
            import pytesseract  # noqa: F401

            return True
        except Exception:  # noqa: BLE001
            return False
    if name == "anthropic":
        try:
            import anthropic  # noqa: F401

            return True
        except Exception:  # noqa: BLE001
            return False
    return False


def media_status(opts: MediaOptions) -> dict[str, Any]:
    """What backends would run for these options (for notes / diagnostics)."""
    ocr = _backend_order(opts.ocr_backend, kind="ocr", has_anthropic=bool(opts.anthropic_api_key)) if opts.ocr else []
    cap = _backend_order(opts.caption_backend, kind="caption", has_anthropic=bool(opts.anthropic_api_key)) if opts.caption else []
    ocr = [n for n in ocr if n != "anthropic" or opts.anthropic_api_key]
    ocr = [n for n in ocr if _backend_importable(n)]
    cap = [n for n in cap if opts.anthropic_api_key and _backend_importable(n)]
    render = False
    try:
        import pypdfium2  # noqa: F401

        render = True
    except Exception:  # noqa: BLE001
        render = False
    return {
        "enabled": opts.enabled,
        "ocr_backends": ocr,
        "caption_backends": cap,
        "pdf_render": render,
        "usable": bool(opts.enabled and (ocr or cap)),
    }


def render_pdf_page(pdf_bytes: bytes, page_index: int, *, scale: float = 1.5) -> bytes | None:
    """Render one 0-based PDF page to PNG bytes via pypdfium2, or None if unavailable."""
    try:
        import pypdfium2 as pdfium
    except Exception:  # noqa: BLE001
        return None
    try:
        doc = pdfium.PdfDocument(pdf_bytes)
        if page_index < 0 or page_index >= len(doc):
            return None
        page = doc[page_index]
        bitmap = page.render(scale=scale)
        pil = bitmap.to_pil()
        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        logger.exception("pdf page render failed page=%s", page_index)
        return None


def pdf_embedded_images(page: Any) -> list[bytes]:
    """Extract raster images from a pypdf page when present."""
    out: list[bytes] = []
    try:
        images = page.images
    except Exception:  # noqa: BLE001
        return out
    for img in images or []:
        try:
            data = img.data
        except Exception:  # noqa: BLE001
            continue
        if data:
            out.append(data)
    return out


def ooxml_slide_images(data: bytes) -> list[tuple[str, bytes]]:
    """Return (label, image_bytes) for PPTX media linked from slides."""
    return _ooxml_part_images(
        data,
        slide_glob=re.compile(r"^ppt/slides/slide(\d+)\.xml$"),
        rels_tmpl="ppt/slides/_rels/slide{num}.xml.rels",
        media_prefix="ppt/media/",
        label_prefix="slide",
    )


def ooxml_docx_images(data: bytes) -> list[tuple[str, bytes]]:
    """Return (label, image_bytes) for DOCX media."""
    out: list[tuple[str, bytes]] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:  # noqa: BLE001
        return out
    with zf:
        names = [n for n in zf.namelist() if n.startswith("word/media/")]
        for i, name in enumerate(names, 1):
            ext = name[name.rfind(".") :].lower()
            if ext not in _IMAGE_EXTS:
                continue
            try:
                raw = zf.read(name)
            except Exception:  # noqa: BLE001
                continue
            if raw:
                out.append((f"document figure {i}", raw))
    return out


def _ooxml_part_images(
    data: bytes,
    *,
    slide_glob: re.Pattern[str],
    rels_tmpl: str,
    media_prefix: str,
    label_prefix: str,
) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:  # noqa: BLE001
        return out
    with zf:
        slides = sorted(
            ((int(m.group(1)), name) for name in zf.namelist() if (m := slide_glob.match(name))),
            key=lambda t: t[0],
        )
        used: set[str] = set()
        for num, _slide in slides:
            rels_name = rels_tmpl.format(num=num)
            targets: list[str] = []
            if rels_name in zf.namelist():
                try:
                    root = ET.fromstring(zf.read(rels_name))
                except Exception:  # noqa: BLE001
                    root = None
                if root is not None:
                    for rel in root:
                        target = rel.attrib.get("Target") or ""
                        typ = rel.attrib.get("Type") or ""
                        if "image" not in typ.lower() and not any(target.lower().endswith(e) for e in _IMAGE_EXTS):
                            continue
                        # Target is relative to ppt/slides/
                        path = "ppt/" + target.replace("../", "")
                        if "/media/" in path.replace("\\", "/"):
                            targets.append(path.replace("\\", "/"))
            fig = 0
            for path in targets:
                if path in used:
                    continue
                try:
                    raw = zf.read(path)
                except Exception:  # noqa: BLE001
                    continue
                if not raw:
                    continue
                used.add(path)
                fig += 1
                out.append((f"{label_prefix} {num} figure {fig}", raw))
        # Orphan media (not linked in rels) still searchable.
        for name in zf.namelist():
            if not name.startswith(media_prefix) or name in used:
                continue
            ext = name[name.rfind(".") :].lower()
            if ext not in _IMAGE_EXTS:
                continue
            try:
                raw = zf.read(name)
            except Exception:  # noqa: BLE001
                continue
            if raw:
                out.append((f"{label_prefix} media {name.rsplit('/', 1)[-1]}", raw))
    return out


def enrich_images(
    labeled_images: list[tuple[str, bytes]],
    opts: MediaOptions,
    *,
    notes: list[str],
    budget: list[int] | None = None,
) -> list[tuple[str, str]]:
    """Run describe_image on labeled images until the per-file budget is spent.

    ``budget`` is a one-element list holding remaining image slots (shared across a file).
    """
    if not opts.enabled:
        return []
    status = media_status(opts)
    if not status["usable"]:
        msg = "images/figures skipped: no OCR or vision backend available"
        if msg not in notes:
            notes.append(msg)
        return []
    remaining = budget[0] if budget is not None else opts.max_images_per_file
    logger.info(
        "media enrich start images=%d budget=%d concurrency=%d ocr_backends=%s caption_backends=%s",
        len(labeled_images),
        remaining,
        opts.vision_concurrency,
        status.get("ocr_backends"),
        status.get("caption_backends"),
    )
    batch: list[tuple[str, bytes]] = []
    for label, raw in labeled_images:
        if remaining <= 0:
            notes.append("images/figures capped for this file")
            logger.info("media enrich capped remaining=0")
            break
        remaining -= 1
        batch.append((label, raw))
    if budget is not None:
        budget[0] = remaining

    items: list[tuple[str, str]] = []
    workers = max(1, min(int(opts.vision_concurrency or 1), len(batch)))

    def _one(pair: tuple[str, bytes]) -> tuple[str, str]:
        label, raw = pair
        logger.info("media enrich image label=%s bytes=%d", label, len(raw))
        return label, describe_image(raw, opts)

    if workers <= 1 or len(batch) <= 1:
        for pair in batch:
            label, text = _one(pair)
            if text:
                items.append((label, text))
    else:
        # Preserve input order in the returned items list.
        results: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_one, pair): pair[0] for pair in batch}
            for fut in as_completed(futs):
                label, text = fut.result()
                if text:
                    results[label] = text
        for label, _raw in batch:
            if label in results:
                items.append((label, results[label]))
    logger.info("media enrich done transcribed=%d", len(items))
    return items
