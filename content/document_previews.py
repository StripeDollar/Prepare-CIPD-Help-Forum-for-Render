from __future__ import annotations

import hashlib
import io
import math
from pathlib import Path

import pymupdf
from django.conf import settings
from django.core.cache import cache
from django.db.models.fields.files import FieldFile
from docx import Document
from PIL import Image, ImageDraw, ImageFont


class DocumentPreviewError(Exception):
    """Raised when a source document cannot be safely rendered as an image preview."""


_CACHE_PREFIX = "content.document-preview:a4-portrait:v1"
_SUPPORTED_EXTENSIONS = {".pdf", ".docx"}
_A4_PORTRAIT_WIDTH = 1400
_A4_PORTRAIT_HEIGHT = 1980


def preview_page_count(document) -> int:
    """Return the number of browser-safe image pages for a source document."""

    data, extension = _document_data(document)
    key = _cache_key(data)
    cached_count = cache.get(_count_cache_key(key))
    if cached_count is not None:
        _validate_page_count(cached_count)
        return cached_count

    if extension == ".pdf":
        count = _pdf_page_count(data)
        _validate_page_count(count)
        cache.set(_count_cache_key(key), count, _cache_timeout())
        return count

    return _cache_docx_pages(data, key)


def preview_page_image(document, page_number: int) -> bytes:
    """Render one source-document page as a watermarked WebP image."""

    if page_number < 1:
        raise DocumentPreviewError("The requested preview page is unavailable.")

    data, extension = _document_data(document)
    key = _cache_key(data)
    count = preview_page_count(document)
    if page_number > count:
        raise DocumentPreviewError("The requested preview page is unavailable.")

    page_key = _page_cache_key(key, page_number)
    cached_page = cache.get(page_key)
    if cached_page is not None:
        return cached_page

    if extension == ".pdf":
        page = _render_pdf_page(data, page_number)
        rendered = _webp_bytes(_watermark(page, page_number))
        cache.set(page_key, rendered, _cache_timeout())
        return rendered

    # _cache_docx_pages stores each page separately. This fallback covers an
    # evicted page while the page-count cache remains populated.
    _cache_docx_pages(data, key, force=True)
    rendered = cache.get(page_key)
    if rendered is None:
        raise DocumentPreviewError("The requested preview page is unavailable.")
    return rendered


def _document_data(document) -> tuple[bytes, str]:
    name = getattr(document, "name", "")
    extension = Path(name).suffix.lower()
    if extension not in _SUPPORTED_EXTENSIONS:
        raise DocumentPreviewError("Only PDF and DOCX documents can be rendered.")

    try:
        if isinstance(document, FieldFile):
            document.open("rb")
            try:
                data = document.read()
            finally:
                document.close()
        else:
            if hasattr(document, "seek"):
                document.seek(0)
            data = document.read()
            if hasattr(document, "seek"):
                document.seek(0)
    except (FileNotFoundError, OSError, ValueError, AttributeError) as error:
        raise DocumentPreviewError("The source document is unavailable.") from error

    if not data:
        raise DocumentPreviewError("The source document is empty.")
    return data, extension


def _pdf_page_count(data: bytes) -> int:
    try:
        with pymupdf.open(stream=data, filetype="pdf") as source:
            return source.page_count
    except (pymupdf.FileDataError, RuntimeError, ValueError) as error:
        raise DocumentPreviewError("The PDF cannot be rendered.") from error


def _render_pdf_page(data: bytes, page_number: int) -> Image.Image:
    try:
        with pymupdf.open(stream=data, filetype="pdf") as source:
            page = source.load_page(page_number - 1)
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(1.65, 1.65), alpha=False)
            rendered = Image.open(io.BytesIO(pixmap.tobytes("png"))).convert("RGB")
            return _a4_portrait_page(rendered)
    except (pymupdf.FileDataError, RuntimeError, ValueError) as error:
        raise DocumentPreviewError("The PDF page cannot be rendered.") from error


def _cache_docx_pages(data: bytes, key: str, *, force: bool = False) -> int:
    cached_count = cache.get(_count_cache_key(key))
    if cached_count is not None and not force:
        return cached_count

    pages = _render_docx_pages(data)
    _validate_page_count(len(pages))
    timeout = _cache_timeout()
    for number, page in enumerate(pages, start=1):
        cache.set(_page_cache_key(key, number), _webp_bytes(_watermark(page, number)), timeout)
    cache.set(_count_cache_key(key), len(pages), timeout)
    return len(pages)


def _render_docx_pages(data: bytes) -> list[Image.Image]:
    try:
        source = Document(io.BytesIO(data))
    except Exception as error:
        raise DocumentPreviewError("The DOCX document cannot be rendered.") from error

    blocks = []
    for paragraph in source.paragraphs:
        text = " ".join(paragraph.text.split())
        if text:
            blocks.append((text, paragraph.style.name.lower().startswith("heading")))

    for table in source.tables:
        for row in table.rows:
            values = [" ".join(cell.text.split()) for cell in row.cells]
            text = " | ".join(value for value in values if value)
            if text:
                blocks.append((text, False))

    if not blocks:
        raise DocumentPreviewError("The DOCX document has no readable text.")

    maximum_characters = int(getattr(settings, "PUBLIC_DOCUMENT_PREVIEW_MAX_CHARACTERS", 250000))
    if sum(len(text) for text, _ in blocks) > maximum_characters:
        raise DocumentPreviewError("The DOCX document is too large to render safely.")

    width, height = _A4_PORTRAIT_WIDTH, _A4_PORTRAIT_HEIGHT
    margin = 100
    page_bottom = height - margin
    body_font = _font(29)
    heading_font = _font(42)
    pages: list[Image.Image] = []
    image, draw, cursor = _new_docx_page(width, height, margin, heading_font)

    for text, is_heading in blocks:
        font = heading_font if is_heading else body_font
        line_height = int(font.getbbox("Ag")[3] * 1.4)
        lines = _wrap_lines(draw, text, font, width - (margin * 2))
        required_height = max(line_height, len(lines) * line_height) + (18 if is_heading else 12)
        if cursor + required_height > page_bottom and cursor > margin + 100:
            pages.append(_a4_portrait_page(image))
            image, draw, cursor = _new_docx_page(width, height, margin, heading_font)

        for line in lines:
            draw.text((margin, cursor), line, fill="#172554", font=font)
            cursor += line_height
        cursor += 18 if is_heading else 12

    pages.append(_a4_portrait_page(image))
    return pages


def _new_docx_page(width: int, height: int, margin: int, heading_font: ImageFont.ImageFont):
    image = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width, 12), fill="#1d4ed8")
    draw.text((margin, margin), "Published document preview", fill="#1e3a8a", font=heading_font)
    return image, draw, margin + 90


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return []

    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _a4_portrait_page(image: Image.Image) -> Image.Image:
    """Fit page content onto a consistent A4 portrait canvas."""

    page = Image.new("RGB", (_A4_PORTRAIT_WIDTH, _A4_PORTRAIT_HEIGHT), "#ffffff")
    content = image.convert("RGB")
    content.thumbnail((_A4_PORTRAIT_WIDTH, _A4_PORTRAIT_HEIGHT), Image.Resampling.LANCZOS)
    position = (
        (_A4_PORTRAIT_WIDTH - content.width) // 2,
        (_A4_PORTRAIT_HEIGHT - content.height) // 2,
    )
    page.paste(content, position)

    maximum_width = int(getattr(settings, "PUBLIC_DOCUMENT_PREVIEW_MAX_WIDTH", 1800))
    if page.width > maximum_width:
        height = math.floor(page.height * (maximum_width / page.width))
        page = page.resize((maximum_width, height), Image.Resampling.LANCZOS)
    return page


def _watermark(image: Image.Image, page_number: int) -> Image.Image:
    rendered = image.convert("RGBA")
    overlay = Image.new("RGBA", rendered.size, (255, 255, 255, 0))
    draw = ImageDraw.Draw(overlay)
    font = _font(max(20, min(rendered.width // 34, 44)))
    label = f"CIPD HELP FORUM | VIEW ONLY | PAGE {page_number}"
    box = draw.textbbox((0, 0), label, font=font)
    label_width = box[2] - box[0]
    label_height = box[3] - box[1]
    positions = (
        ((rendered.width - label_width) // 2, rendered.height // 4),
        ((rendered.width - label_width) // 2, (rendered.height * 2) // 3),
    )
    for position in positions:
        draw.text(position, label, fill=(30, 64, 175, 62), font=font)
    draw.text(
        (rendered.width - label_width - 34, rendered.height - label_height - 30),
        f"Page {page_number}",
        fill=(30, 64, 175, 130),
        font=font,
    )
    return Image.alpha_composite(rendered, overlay).convert("RGB")


def _font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default()


def _webp_bytes(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.save(output, format="WEBP", quality=82, method=6)
    return output.getvalue()


def _validate_page_count(count: int) -> None:
    maximum_pages = int(getattr(settings, "PUBLIC_DOCUMENT_PREVIEW_MAX_PAGES", 60))
    if count < 1:
        raise DocumentPreviewError("The source document has no renderable pages.")
    if count > maximum_pages:
        raise DocumentPreviewError(f"Published document previews are limited to {maximum_pages} pages.")


def _cache_key(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _count_cache_key(key: str) -> str:
    return f"{_CACHE_PREFIX}:{key}:count"


def _page_cache_key(key: str, page_number: int) -> str:
    return f"{_CACHE_PREFIX}:{key}:page:{page_number}"


def _cache_timeout() -> int:
    return int(getattr(settings, "PUBLIC_DOCUMENT_PREVIEW_CACHE_SECONDS", 600))
