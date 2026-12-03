"""OCR / figure caption path for PDF sparse pages and OOXML media."""

from __future__ import annotations

import io
import zipfile
from unittest.mock import patch

from me3.documents.extract import extract
from me3.documents.media import (
    MediaOptions,
    describe_image,
    enrich_images,
    ooxml_slide_images,
)


def _png(color: tuple[int, int, int] = (20, 40, 60), size: tuple[int, int] = (64, 48)) -> bytes:
    from PIL import Image

    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _pptx_with_image(slide_text: str, image: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        paras = f"<a:p><a:r><a:t>{slide_text}</a:t></a:r></a:p>"
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            f"<p:cSld><p:spTree>{paras}</p:spTree></p:cSld></p:sld>"
        )
        z.writestr("ppt/slides/slide1.xml", xml)
        z.writestr(
            "ppt/slides/_rels/slide1.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            'Target="../media/chart1.png"/>'
            "</Relationships>",
        )
        z.writestr("ppt/media/chart1.png", image)
    return buf.getvalue()


def test_ooxml_slide_images_maps_media_to_slide():
    png = _png()
    labeled = ooxml_slide_images(_pptx_with_image("Title", png))
    assert labeled
    assert labeled[0][0].startswith("slide 1 figure")
    assert labeled[0][1][:4] == b"\x89PNG"


def test_describe_image_prefers_ocr_then_caption():
    opts = MediaOptions(enabled=True, ocr=True, caption=True, ocr_backend="rapidocr", caption_backend="anthropic")
    with (
        patch("me3.documents.media._ocr_rapidocr", return_value="Revenue 42"),
        patch("me3.documents.media.caption_image") as cap,
    ):
        text = describe_image(_png(), opts)
    assert text == "Revenue 42"
    cap.assert_not_called()


def test_describe_image_falls_back_to_caption_when_ocr_thin():
    opts = MediaOptions(
        enabled=True,
        ocr=True,
        caption=True,
        ocr_backend="rapidocr",
        caption_backend="anthropic",
        anthropic_api_key="sk-test",
    )
    with (
        patch("me3.documents.media._ocr_rapidocr", return_value="x"),
        patch("me3.documents.media._anthropic_vision", return_value="Bar chart of Q3 sales by region"),
    ):
        text = describe_image(_png(), opts)
    assert "Bar chart of Q3 sales" in text


def test_describe_image_anthropic_uses_one_combined_call():
    opts = MediaOptions(
        enabled=True,
        ocr=True,
        caption=True,
        ocr_backend="anthropic",
        caption_backend="anthropic",
        anthropic_api_key="sk-test",
    )
    with patch(
        "me3.documents.media._anthropic_vision",
        return_value="In Laguna province, farmers are incorporating rice straw.",
    ) as vision:
        text = describe_image(_png(), opts)
    assert "Laguna" in text
    assert vision.call_count == 1
    prompt = vision.call_args.args[2]
    assert "callout" in prompt


def test_extract_pdf_figure_page_uses_page_render_not_embeds():
    from doc_corpus import _pdf

    pdf = _pdf(["FIGURE 10.1 Rice field. Caption under the photo."])
    opts = MediaOptions(
        enabled=True,
        ocr=True,
        caption=False,
        ocr_backend="anthropic",
        anthropic_api_key="sk-test",
    )
    with (
        patch("me3.documents.extract.render_pdf_page", return_value=_png()) as render,
        patch("me3.documents.extract.pdf_embedded_images", return_value=[_png(), _png()]) as embeds,
        patch("me3.documents.media.describe_image", return_value="Laguna province callout") as describe,
    ):
        res = extract("pdf", pdf, chunk_chars=900, media=opts)
    render.assert_called()
    embeds.assert_not_called()
    assert describe.call_count == 1
    assert any("Laguna province callout" in text for _, text in res.items)


def test_enrich_images_respects_budget_and_notes_missing_backend():
    opts = MediaOptions(enabled=True, ocr=True, caption=False, ocr_backend="off")
    notes: list[str] = []
    items = enrich_images([("slide 1 figure 1", _png())], opts, notes=notes)
    assert items == []
    assert any("no OCR or vision backend" in n for n in notes)

    opts2 = MediaOptions(
        enabled=True,
        ocr=True,
        caption=False,
        ocr_backend="anthropic",
        anthropic_api_key="sk-test",
        max_images_per_file=1,
    )
    notes2: list[str] = []
    budget = [1]
    with patch("me3.documents.media.describe_image", return_value="Axis labels: North South"):
        items2 = enrich_images(
            [("a", _png()), ("b", _png())],
            opts2,
            notes=notes2,
            budget=budget,
        )
    assert len(items2) == 1
    assert budget[0] == 0
    assert any("capped" in n for n in notes2)


def test_extract_pptx_includes_figure_text_when_media_enabled():
    pptx = _pptx_with_image("Roadmap", _png())
    opts = MediaOptions(
        enabled=True,
        ocr=True,
        caption=False,
        ocr_backend="anthropic",
        anthropic_api_key="sk-test",
    )
    with patch("me3.documents.media.describe_image", return_value="Launch timeline March"):
        res = extract("pptx", pptx, chunk_chars=900, media=opts)
    labels = [lab for lab, _ in res.items]
    assert "slide 1" in labels
    assert any(lab.startswith("slide 1 figure") for lab in labels)
    assert any("Launch timeline March" in text for _, text in res.items)


def test_extract_pdf_unchanged_without_media():
    from doc_corpus import _pdf

    pdf = extract("pdf", _pdf(["Warranty is two years"]), chunk_chars=900, media=MediaOptions(enabled=False))
    assert pdf.items[0][0] == "page 1"
    assert "Warranty is two years" in pdf.items[0][1]
