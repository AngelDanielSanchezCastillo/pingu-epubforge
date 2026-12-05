"""Geometric PDF-to-reflowable-EPUB converter powered by optional PyMuPDF."""

from __future__ import annotations

import datetime
import hashlib
import importlib
import io
import re
import statistics
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any
from xml.sax.saxutils import escape

from PIL import Image, UnidentifiedImageError

from pingu_epubforge.core.cover_utils import (
    DEFAULT_COVER_SIZE,
    find_sidecar_cover_image,
    fit_illustration_bytes,
    load_external_cover_bytes,
    normalize_cover_bytes,
    parse_cover_size,
    render_centered_svg_page_xhtml,
    render_cover_xhtml,
)
from pingu_epubforge.core.epub_io import EPUB_MIMETYPE_BYTES, EpubArchive
from pingu_epubforge.core.models import PdfConvertReport
from pingu_epubforge.tools.auditor import audit_epub

_NUMBERED_CHAPTER_RE = re.compile(
    r"^(?:chapter|cap[íi]tulo|part|parte|book|libro|act|acto|volume|volumen)"
    r"\s+(?:[0-9]+|[ivxlcdm]+)\b.{0,80}$",
    re.IGNORECASE,
)
_STANDALONE_SECTION_RE = re.compile(
    r"^(?:prologue|pr[óo]logo|epilogue|ep[íi]logo|interlude|interludio|"
    r"afterword|postfacio|preface|prefacio|appendix|ap[ée]ndice|"
    r"introduction|introducci[óo]n|extra)(?:\s*[:\-—].{0,70})?$",
    re.IGNORECASE,
)
_SENTENCE_END_CHARS = (".", "!", "?", "…", '"', "”", "»", "’", "'", ")", "]")
_PDF_DATE_RE = re.compile(r"(?:D:)?(\d{4})(\d{2})?(\d{2})?")
_EMAIL_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _sanitize_pdf_author(raw_author: str | None) -> str:
    """Return a clean author string, ignoring raw email addresses from PDF metadata.

    Amazon Send to Kindle ingestion filters can reject EPUBs whose ``<dc:creator>``
    is a raw email address inherited from a PDF's author field.
    """
    cleaned = (raw_author or "").strip()
    if not cleaned or _EMAIL_ADDRESS_RE.match(cleaned):
        return "Unknown Author"
    return cleaned


def _parse_pdf_iso_date(raw_date: str | None) -> str | None:
    """Parse a PDF metadata date (e.g. ``D:20250124120000Z``) into ``YYYY-MM-DD``."""
    if not raw_date:
        return None
    match = _PDF_DATE_RE.search(raw_date.strip())
    if match is None:
        return None
    year = int(match.group(1))
    month = int(match.group(2) or "1")
    day = int(match.group(3) or "1")
    try:
        return datetime.date(year, month, day).isoformat()
    except ValueError:
        return None


_DEFAULT_CSS = """\
body {
  font-family: Georgia, "Times New Roman", serif;
  line-height: 1.55;
  margin: 1em;
}
h1, h2 {
  text-align: center;
  margin-top: 1.5em;
  margin-bottom: 1em;
  page-break-after: avoid;
}
p {
  margin: 0 0 0.5em 0;
  text-indent: 1.2em;
}
h1 + p, h2 + p {
  text-indent: 0;
}
.illustration-page {
  text-align: center;
  page-break-before: always;
  page-break-after: always;
  margin: 0;
  padding: 0;
}
.illustration-page img {
  max-width: 100%;
  max-height: 95vh;
  height: auto;
}
"""


@dataclass(frozen=True)
class _TextLine:
    """Single extracted text line with page bounding-box geometry and typography."""

    page_idx: int
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    font_size: float
    is_bold: bool


@dataclass(frozen=True)
class _ImagePlacement:
    """Image placement recorded on a single PDF page."""

    page_idx: int
    xref: int
    sha256: str
    area_ratio: float
    y0: float
    raw_bytes: bytes
    pixel_width: int = 0
    pixel_height: int = 0


def _cover_candidate_score(plc: _ImagePlacement) -> tuple[int, float, float]:
    """Score a cover candidate: prefer visible portrait artwork (~1:1.6) over landscape."""
    is_portrait = 1 if (plc.pixel_height > plc.pixel_width and plc.area_ratio >= 0.20) else 0
    ratio = plc.pixel_height / max(1, plc.pixel_width)
    return (is_portrait, round(plc.area_ratio, 2), -abs(ratio - 1.6))


@dataclass
class _SpineSection:
    """XHTML document entry destined for the generated EPUB spine."""

    item_id: str
    filename: str
    title: str
    xhtml_bytes: bytes
    in_toc: bool = True
    has_svg: bool = False


@dataclass
class _ImageAsset:
    """Extracted illustration or cover asset destined for ``OEBPS/images/``."""

    item_id: str
    filename: str
    media_type: str
    data: bytes
    is_cover: bool = False


@dataclass
class _ChapterDraft:
    """Mutable draft accumulating reconstructed paragraphs for a single chapter."""

    title: str
    paragraphs: list[str] = field(default_factory=list)
    in_toc: bool = True


def _import_pymupdf() -> ModuleType:
    """Import PyMuPDF lazily and raise an actionable error when the [pdf] extra is missing."""
    try:
        return importlib.import_module("pymupdf")
    except ModuleNotFoundError as exc:
        raise ImportError(
            "PyMuPDF is required for pdf2epub. Install the optional [pdf] extra:\n"
            "  pip install 'pingu-epubforge[pdf]'  (or: uv add 'pingu-epubforge[pdf]')"
        ) from exc


def _has_real_transparency(image: Image.Image) -> bool:
    """Return ``True`` if a Pillow image contains non-opaque pixels."""
    if image.mode in {"RGBA", "LA"}:
        extrema = image.getchannel("A").getextrema()
        return (
            isinstance(extrema, tuple)
            and len(extrema) == 2
            and isinstance(extrema[0], int | float)
            and extrema[0] < 255
        )
    if image.mode == "P" and "transparency" in image.info:
        extrema = image.convert("RGBA").getchannel("A").getextrema()
        return (
            isinstance(extrema, tuple)
            and len(extrema) == 2
            and isinstance(extrema[0], int | float)
            and extrema[0] < 255
        )
    return False


def _prepare_illustration_bytes(
    raw_bytes: bytes,
    *,
    jpeg_quality: int = 85,
    fit_portrait: bool = True,
    target_size: tuple[int, int] = (1600, 2560),
) -> tuple[bytes, str, str, int, int]:
    """Normalize an extracted illustration to JPEG (or PNG if transparent) with dimensions.

    When ``fit_portrait`` is ``True``, portrait illustrations whose aspect ratio is close
    to ``target_size`` are gently fitted to match full-page proportion so facing pages align
    evenly; horizontal/landscape or transparent artwork is never cropped.

    Returns:
        ``(encoded_bytes, extension, media_type, width, height)``.
    """
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.load()
            if _has_real_transparency(img):
                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                return buf.getvalue(), ".png", "image/png", img.size[0], img.size[1]
            if fit_portrait:
                fitted_bytes, fw, fh, _ = fit_illustration_bytes(
                    raw_bytes,
                    target_size=target_size,
                    quality=jpeg_quality,
                )
                return fitted_bytes, ".jpg", "image/jpeg", fw, fh
            rgb = img.convert("RGB") if img.mode != "RGB" else img
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=jpeg_quality, optimize=True, progressive=False)
            return buf.getvalue(), ".jpg", "image/jpeg", rgb.size[0], rgb.size[1]
    except (UnidentifiedImageError, OSError):
        return raw_bytes, ".jpg", "image/jpeg", 1600, 2560


def _extract_page_lines(
    page: Any,
    page_idx: int,
    *,
    margin_top_ratio: float,
    margin_bottom_ratio: float,
    margin_left_ratio: float,
    margin_right_ratio: float,
) -> list[_TextLine]:
    """Extract cropped text lines and typography metrics from a PDF page."""
    rect = page.rect
    page_w = float(rect.width)
    page_h = float(rect.height)
    crop_top = page_h * margin_top_ratio
    crop_bottom = page_h * (1.0 - margin_bottom_ratio)
    crop_left = page_w * margin_left_ratio
    crop_right = page_w * (1.0 - margin_right_ratio)

    text_dict = page.get_text("dict")
    lines: list[_TextLine] = []

    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            bbox = line.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            x0, y0, x1, y1 = (float(v) for v in bbox)
            cy = (y0 + y1) / 2.0
            if cy < crop_top or cy > crop_bottom or x1 < crop_left or x0 > crop_right:
                continue

            parts: list[str] = []
            weighted_size = 0.0
            total_chars = 0
            bold_chars = 0

            for span in line.get("spans", []):
                span_text = str(span.get("text", ""))
                if not span_text:
                    continue
                parts.append(span_text)
                stripped_len = len(span_text.strip())
                if stripped_len > 0:
                    size = float(span.get("size", 11.0))
                    flags = int(span.get("flags", 0))
                    font_name = str(span.get("font", "")).lower()
                    weighted_size += size * stripped_len
                    total_chars += stripped_len
                    if (flags & 16) or "bold" in font_name:
                        bold_chars += stripped_len

            full_text = "".join(parts).strip()
            if not full_text or total_chars == 0:
                continue

            lines.append(
                _TextLine(
                    page_idx=page_idx,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    text=full_text,
                    font_size=weighted_size / total_chars,
                    is_bold=(bold_chars / total_chars) >= 0.6,
                )
            )

    lines.sort(key=lambda ln: (round(ln.y0, 1), ln.x0))
    return lines


def _extract_page_images(doc: Any, page: Any, page_idx: int) -> list[_ImagePlacement]:
    """Extract visible embedded image placements clipped to the PDF page cropbox."""
    rect = page.rect
    page_x0, page_y0 = float(rect.x0), float(rect.y0)
    page_x1, page_y1 = float(rect.x1), float(rect.y1)
    page_area = max(1.0, (page_x1 - page_x0) * (page_y1 - page_y0))
    placements: list[_ImagePlacement] = []
    seen_xrefs_on_page: set[int] = set()

    for info in page.get_image_info(xrefs=True):
        xref = int(info.get("xref", 0))
        if xref <= 0 or xref in seen_xrefs_on_page:
            continue
        bbox = info.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        x0, y0, x1, y1 = (float(v) for v in bbox)
        vis_w = max(0.0, min(x1, page_x1) - max(x0, page_x0))
        vis_h = max(0.0, min(y1, page_y1) - max(y0, page_y0))
        vis_area = vis_w * vis_h
        if vis_area <= 0.0:
            # Skip off-canvas / pasteboard images outside the visible page bounds.
            continue
        area_ratio = min(1.0, vis_area / page_area)

        extracted = doc.extract_image(xref)
        if not extracted or not extracted.get("image"):
            continue
        raw_bytes = bytes(extracted["image"])
        digest = hashlib.sha256(raw_bytes).hexdigest()
        pixel_w = int(extracted.get("width", 0) or 0)
        pixel_h = int(extracted.get("height", 0) or 0)

        seen_xrefs_on_page.add(xref)
        placements.append(
            _ImagePlacement(
                page_idx=page_idx,
                xref=xref,
                sha256=digest,
                area_ratio=area_ratio,
                y0=max(y0, page_y0),
                raw_bytes=raw_bytes,
                pixel_width=pixel_w,
                pixel_height=pixel_h,
            )
        )

    placements.sort(key=lambda p: p.y0)
    return placements


def _is_chapter_heading(
    line: _TextLine,
    *,
    median_body_size: float,
    heading_size_ratio: float,
) -> bool:
    """Decide whether a text line represents a chapter or section heading."""
    text = line.text.strip()
    if not text or len(text) > 90 or text.endswith((",", ";")):
        return False

    larger_font = line.font_size >= median_body_size * heading_size_ratio
    slightly_larger_or_bold = line.font_size >= median_body_size * 1.12 or line.is_bold

    if _NUMBERED_CHAPTER_RE.match(text):
        # Accept numbered chapters (e.g. "Chapter 1", "Capítulo II") unless clearly long prose.
        return not text.endswith(".") or slightly_larger_or_bold
    if _STANDALONE_SECTION_RE.match(text):
        return not text.endswith(".") or slightly_larger_or_bold
    return larger_font and not text.endswith(".")


def _join_wrapped_text(current: str, next_text: str) -> str:
    """Merge a hard-wrapped continuation line into ``current`` without altering wording."""
    if not current:
        return next_text
    if (
        current.endswith("-")
        and not current.endswith("--")
        and len(current) >= 2
        and current[-2].isalpha()
        and next_text
        and next_text[0].islower()
    ):
        return current[:-1] + next_text
    return f"{current} {next_text}"


def _render_chapter_xhtml(
    title: str,
    paragraphs: list[str],
    *,
    anchor_id: str,
    show_heading: bool = True,
    language: str = "en",
) -> bytes:
    """Render a clean reflowable EPUB 3.0 XHTML5 chapter document."""
    p_html = "\n".join(f"  <p>{escape(p)}</p>" for p in paragraphs)
    heading_line = f'  <h1 id="{escape(anchor_id)}">{escape(title)}</h1>\n' if show_heading else ""
    lang_esc = escape(language or "en")
    doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang_esc}">\n'
        "<head>\n"
        f"  <title>{escape(title)}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles.css"/>\n'
        "</head>\n"
        "<body>\n"
        f"{heading_line}"
        f"{p_html}\n"
        "</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def _render_illustration_xhtml(
    title: str,
    image_href: str,
    width: int,
    height: int,
    *,
    language: str = "en",
) -> bytes:
    """Render a dedicated full-page centered SVG illustration EPUB 3.0 XHTML document."""
    return render_centered_svg_page_xhtml(
        image_href,
        width,
        height,
        title=title,
        language=language,
        epub3=True,
    )


def _render_container_xml() -> bytes:
    """Render META-INF/container.xml pointing to OEBPS/content.opf."""
    return (
        b'<?xml version="1.0" encoding="utf-8"?>\n'
        b'<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        b"  <rootfiles>\n"
        b'    <rootfile full-path="OEBPS/content.opf" '
        b'media-type="application/oebps-package+xml"/>\n'
        b"  </rootfiles>\n"
        b"</container>\n"
    )


def _render_opf(
    *,
    title: str,
    author: str,
    language: str,
    book_id: str,
    sections: list[_SpineSection],
    images: list[_ImageAsset],
    date: str | None = None,
    publisher: str | None = None,
    description: str | None = None,
    subjects: Sequence[str] | None = None,
    series: str | None = None,
    series_index: str | None = None,
) -> bytes:
    """Render a valid OPF package document with full Dublin Core & series metadata."""
    manifest_lines = [
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="css" href="styles.css" media-type="text/css"/>',
    ]
    spine_lines: list[str] = []

    for sec in sections:
        svg_prop = ' properties="svg"' if sec.has_svg else ""
        manifest_lines.append(
            f'    <item id="{escape(sec.item_id)}" href="{escape(sec.filename)}" '
            f'media-type="application/xhtml+xml"{svg_prop}/>'
        )
        spine_lines.append(f'    <itemref idref="{escape(sec.item_id)}"/>')

    cover_item_id: str | None = None
    for img in images:
        props_attr = ' properties="cover-image"' if img.is_cover else ""
        if img.is_cover:
            cover_item_id = img.item_id
        manifest_lines.append(
            f'    <item id="{escape(img.item_id)}" href="{escape(img.filename)}" '
            f'media-type="{escape(img.media_type)}"{props_attr}/>'
        )

    modified_ts = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    extra_meta: list[str] = [f'    <meta property="dcterms:modified">{modified_ts}</meta>']
    if date:
        extra_meta.append(f"    <dc:date>{escape(date)}</dc:date>")
    if publisher:
        extra_meta.append(f"    <dc:publisher>{escape(publisher)}</dc:publisher>")
    if description:
        extra_meta.append(f"    <dc:description>{escape(description)}</dc:description>")
    if subjects:
        for subj in subjects:
            cleaned = subj.strip()
            if cleaned:
                extra_meta.append(f"    <dc:subject>{escape(cleaned)}</dc:subject>")
    has_series = bool(series and series.strip())
    if has_series and series is not None:
        s_clean = escape(series.strip())
        extra_meta.append(f'    <meta name="calibre:series" content="{s_clean}"/>')
        extra_meta.append(
            f'    <meta property="belongs-to-collection" id="series-collection">{s_clean}</meta>'
        )
    if series_index and series_index.strip():
        si_clean = escape(series_index.strip())
        extra_meta.append(f'    <meta name="calibre:series_index" content="{si_clean}"/>')
        if has_series:
            extra_meta.append(
                f'    <meta refines="#series-collection" property="group-position">'
                f"{si_clean}</meta>"
            )
    if cover_item_id:
        extra_meta.append(f'    <meta name="cover" content="{escape(cover_item_id)}"/>')

    extra_meta_xml = "\n" + "\n".join(extra_meta)
    manifest_xml = "\n".join(manifest_lines)
    spine_xml = "\n".join(spine_lines)
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="BookId">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f"    <dc:title>{escape(title)}</dc:title>\n"
        f"    <dc:creator>{escape(author)}</dc:creator>\n"
        f"    <dc:language>{escape(language)}</dc:language>\n"
        f'    <dc:identifier id="BookId">{escape(book_id)}</dc:identifier>'
        f"{extra_meta_xml}\n"
        "  </metadata>\n"
        "  <manifest>\n"
        f"{manifest_xml}\n"
        "  </manifest>\n"
        '  <spine toc="ncx">\n'
        f"{spine_xml}\n"
        "  </spine>\n"
        "</package>\n"
    )
    return xml.encode("utf-8")


def _render_ncx(title: str, book_id: str, sections: list[_SpineSection]) -> bytes:
    """Render EPUB 2 ``toc.ncx`` for TOC-eligible spine sections."""
    toc_sections = [s for s in sections if s.in_toc] or sections[:1]
    nav_points = [
        (
            f'    <navPoint id="navPoint-{idx}" playOrder="{idx}">\n'
            f"      <navLabel><text>{escape(sec.title)}</text></navLabel>\n"
            f'      <content src="{escape(sec.filename)}"/>\n'
            "    </navPoint>"
        )
        for idx, sec in enumerate(toc_sections, start=1)
    ]
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="{escape(book_id)}"/>\n'
        '    <meta name="dtb:depth" content="1"/>\n'
        '    <meta name="dtb:totalPageCount" content="0"/>\n'
        '    <meta name="dtb:maxPageNumber" content="0"/>\n'
        "  </head>\n"
        f"  <docTitle><text>{escape(title)}</text></docTitle>\n"
        "  <navMap>\n" + "\n".join(nav_points) + "\n  </navMap>\n"
        "</ncx>\n"
    )
    return xml.encode("utf-8")


def _render_nav(title: str, sections: list[_SpineSection], *, language: str = "en") -> bytes:
    """Render strict EPUB 3.0 ``nav.xhtml``."""
    toc_sections = [s for s in sections if s.in_toc] or sections[:1]
    items = "\n".join(
        f'        <li><a href="{escape(sec.filename)}">{escape(sec.title)}</a></li>'
        for sec in toc_sections
    )
    lang_esc = escape(language or "en")
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        f'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang_esc}">\n'
        "<head>\n"
        f"  <title>{escape(title)}</title>\n"
        "</head>\n"
        "<body>\n"
        '  <nav epub:type="toc" id="toc">\n'
        "    <h1>Table of Contents</h1>\n"
        "    <ol>\n"
        f"{items}\n"
        "    </ol>\n"
        "  </nav>\n"
        "</body>\n"
        "</html>\n"
    )
    return xml.encode("utf-8")


def pdf_to_epub(
    input_path: Path | str,
    output_path: Path | str | None = None,
    *,
    title: str | None = None,
    author: str | None = None,
    language: str = "en",
    publisher: str | None = None,
    date: str | None = None,
    description: str | None = None,
    subjects: Sequence[str] | None = None,
    identifier: str | None = None,
    series: str | None = None,
    series_index: str | None = None,
    margin_top_ratio: float = 0.07,
    margin_bottom_ratio: float = 0.07,
    margin_left_ratio: float = 0.03,
    margin_right_ratio: float = 0.03,
    min_illustration_area_ratio: float = 0.15,
    repeated_image_threshold: int = 3,
    heading_size_ratio: float = 1.35,
    paragraph_gap_ratio: float = 0.75,
    jpeg_quality: int = 85,
    extract_cover: bool = True,
    cover_size: str | None = DEFAULT_COVER_SIZE,
    cover_search_pages: int = 5,
    cover_page: int | None = None,
    cover_image_index: int | None = None,
    cover_image: Path | str | None = None,
    fit_illustrations: bool = True,
) -> PdfConvertReport:
    """Convert a digitally typeset PDF into a clean, reflowable EPUB archive.

    Uses bounding-box geometry to:
    1. Exclude top/bottom/side margin zones (running headers, footers, page numbers).
    2. Classify embedded images: discard repeated logos/watermarks and tiny icons,
       keeping large illustrations in dedicated centered XHTML pages.
    3. Reconstruct paragraphs from hard-wrapped lines using vertical spacing,
       indentation, and sentence punctuation without altering the author's wording.
    4. Detect chapter headings by typography and regex patterns, splitting chapters
       into valid XHTML files with generated ``content.opf``, ``toc.ncx``, and
       EPUB 3 ``nav.xhtml``, then auditing the generated EPUB automatically.

    Args:
        input_path: Source ``.pdf`` file path.
        output_path: Destination ``.epub`` path (defaults to ``<stem>.epub``).
        title: Optional book title override (falls back to PDF metadata or filename).
        author: Optional author override (falls back to PDF metadata or ``"Unknown"``).
        language: BCP 47 language tag (default ``"en"``).
        margin_top_ratio: Fraction of page height cropped at top (default ``0.07``).
        margin_bottom_ratio: Fraction of page height cropped at bottom (default ``0.07``).
        margin_left_ratio: Fraction of page width cropped on the left (default ``0.03``).
        margin_right_ratio: Fraction of page width cropped on the right (default ``0.03``).
        min_illustration_area_ratio: Minimum page-area fraction for an image to be
            kept as an illustration (default ``0.15``).
        repeated_image_threshold: Discard images repeated across at least this many
            distinct pages (default ``3``).
        heading_size_ratio: Font-size ratio above median body size to detect headings.
        paragraph_gap_ratio: Vertical line-gap ratio above median line height to split
            paragraphs.
        jpeg_quality: JPEG quality for opaque extracted illustrations (default ``85``).

    Returns:
        A :class:`PdfConvertReport` summarizing extraction metrics and post-audit results.
    """
    if not (0.0 <= margin_top_ratio < 0.45 and 0.0 <= margin_bottom_ratio < 0.45):
        raise ValueError("margin_top_ratio and margin_bottom_ratio must be in [0.0, 0.45).")
    if not (0.0 <= margin_left_ratio < 0.45 and 0.0 <= margin_right_ratio < 0.45):
        raise ValueError("margin_left_ratio and margin_right_ratio must be in [0.0, 0.45).")
    if not (0.0 < min_illustration_area_ratio <= 1.0):
        raise ValueError("min_illustration_area_ratio must be in (0.0, 1.0].")
    if repeated_image_threshold < 2:
        raise ValueError("repeated_image_threshold must be at least 2.")
    if cover_search_pages < 1:
        raise ValueError("cover_search_pages must be at least 1.")
    if cover_image is not None and (cover_page is not None or cover_image_index is not None):
        raise ValueError("Cannot specify cover_image together with cover_page/cover_image_index.")
    if cover_page is not None and cover_page < 1:
        raise ValueError("cover_page is 1-based and must be at least 1.")
    if cover_image_index is not None and cover_image_index < 1:
        raise ValueError("cover_image_index is 1-based and must be at least 1.")
    parsed_cover_size = parse_cover_size(cover_size)
    illus_target_size = parsed_cover_size or (1600, 2560)

    src = Path(input_path)
    if not src.is_file():
        raise FileNotFoundError(f"PDF file not found: {src}")

    dest = Path(output_path) if output_path is not None else src.with_suffix(".epub")
    pymupdf = _import_pymupdf()

    doc = pymupdf.open(str(src))
    try:
        meta = doc.metadata or {}
        resolved_title = (
            (title or str(meta.get("title") or "")).strip()
            or src.stem.replace("_", " ").strip()
            or src.stem
        )
        resolved_author = (
            author.strip()
            if author and author.strip()
            else _sanitize_pdf_author(str(meta.get("author") or ""))
        )
        resolved_date = (
            (date.strip() if date else None)
            or _parse_pdf_iso_date(str(meta.get("creationDate") or ""))
            or datetime.date.today().isoformat()
        )
        page_count = len(doc)

        lines_by_page: dict[int, list[_TextLine]] = {}
        images_by_page: dict[int, list[_ImagePlacement]] = {}
        all_lines: list[_TextLine] = []

        pages_by_xref: dict[int, set[int]] = defaultdict(set)
        pages_by_hash: dict[str, set[int]] = defaultdict(set)

        for page_idx in range(page_count):
            page = doc[page_idx]
            page_lines = _extract_page_lines(
                page,
                page_idx,
                margin_top_ratio=margin_top_ratio,
                margin_bottom_ratio=margin_bottom_ratio,
                margin_left_ratio=margin_left_ratio,
                margin_right_ratio=margin_right_ratio,
            )
            lines_by_page[page_idx] = page_lines
            all_lines.extend(page_lines)

            placements = _extract_page_images(doc, page, page_idx)
            images_by_page[page_idx] = placements
            for plc in placements:
                pages_by_xref[plc.xref].add(page_idx)
                pages_by_hash[plc.sha256].add(page_idx)
    finally:
        doc.close()

    # Classify images: filter repeated headers/watermarks and tiny icons
    effective_repeat = (
        repeated_image_threshold if page_count >= repeated_image_threshold else (page_count + 1)
    )
    kept_images_by_page: dict[int, list[_ImagePlacement]] = defaultdict(list)
    discarded_repeated = 0
    discarded_small = 0

    for page_idx in range(page_count):
        for plc in images_by_page.get(page_idx, []):
            is_repeated = (
                len(pages_by_xref[plc.xref]) >= effective_repeat
                or len(pages_by_hash[plc.sha256]) >= effective_repeat
            )
            if is_repeated:
                discarded_repeated += 1
                continue
            if plc.area_ratio < min_illustration_area_ratio:
                discarded_small += 1
                continue
            kept_images_by_page[page_idx].append(plc)

    # Typography baseline across extracted body lines
    if all_lines:
        body_sizes = [ln.font_size for ln in all_lines]
        median_body_size = statistics.median(body_sizes)
        line_heights = [max(1.0, ln.y1 - ln.y0) for ln in all_lines]
        median_line_height = statistics.median(line_heights)
        sorted_x0 = sorted(ln.x0 for ln in all_lines)
        typical_left = sorted_x0[len(sorted_x0) // 4]
        sorted_x1 = sorted(ln.x1 for ln in all_lines)
        typical_right = sorted_x1[int(len(sorted_x1) * 0.85)]
    else:
        median_body_size = 11.0
        median_line_height = 14.0
        typical_left = 72.0
        typical_right = 520.0

    # Reconstruct chapters, paragraphs, and illustration pages in reading order
    spine_sections: list[_SpineSection] = []
    image_assets: list[_ImageAsset] = []
    has_cover = False
    cover_dimensions: tuple[int, int] | None = None

    # Cover resolution priority:
    # 1. Explicit external `cover_image` (supports TIFF, PNG, WebP, BMP, GIF, JPG -> JPEG)
    # 2. Explicit 1-based `cover_page` inside the PDF (errors if page has no image)
    # 3. Automatic sidecar image with same stem next to the PDF (e.g. Book.pdf + Book.tiff)
    # 4. Auto-detect within the first `cover_search_pages` (default 5) before chapters start
    def _attach_cover_asset(
        cov_bytes: bytes,
        cov_ext: str,
        cov_mtype: str,
        cov_w: int,
        cov_h: int,
    ) -> None:
        nonlocal has_cover, cover_dimensions
        cover_rel = f"images/cover{cov_ext}"
        image_assets.append(
            _ImageAsset(
                item_id="cover-image",
                filename=cover_rel,
                media_type=cov_mtype,
                data=cov_bytes,
                is_cover=True,
            )
        )
        spine_sections.append(
            _SpineSection(
                item_id="cover",
                filename="cover.xhtml",
                title="Cover",
                xhtml_bytes=render_cover_xhtml(
                    cover_rel,
                    cov_w,
                    cov_h,
                    title=resolved_title,
                    language=language,
                    epub3=True,
                ),
                in_toc=False,
                has_svg=True,
            )
        )
        has_cover = True
        cover_dimensions = (cov_w, cov_h)

    if cover_image is not None:
        cov_bytes, cov_w, cov_h = load_external_cover_bytes(
            cover_image,
            cover_size=cover_size,
            quality=max(jpeg_quality, 85),
        )
        _attach_cover_asset(cov_bytes, ".jpg", "image/jpeg", cov_w, cov_h)
    elif cover_page is not None or cover_image_index is not None:
        target_cover_page = cover_page if cover_page is not None else 1
        if target_cover_page > page_count:
            raise ValueError(
                f"cover_page={target_cover_page} is out of range for PDF with {page_count} page(s)."
            )
        page_idx = target_cover_page - 1
        page_all_imgs = images_by_page.get(page_idx, [])
        page_kept_imgs = kept_images_by_page.get(page_idx, [])
        pool = page_kept_imgs if page_kept_imgs else page_all_imgs
        if not pool:
            raise ValueError(
                f"Page {target_cover_page} does not contain an image visible on the page."
            )
        if cover_image_index is not None:
            if cover_image_index > len(pool):
                raise ValueError(
                    f"cover_image_index={cover_image_index} is out of range: "
                    f"page {target_cover_page} has {len(pool)} visible image(s)."
                )
            chosen = pool[cover_image_index - 1]
        else:
            chosen = max(pool, key=_cover_candidate_score)
        if chosen in page_kept_imgs:
            page_kept_imgs.remove(chosen)
        if parsed_cover_size is not None:
            cov_bytes, cov_w, cov_h = normalize_cover_bytes(
                chosen.raw_bytes,
                parsed_cover_size,
                quality=max(jpeg_quality, 85),
            )
            _attach_cover_asset(cov_bytes, ".jpg", "image/jpeg", cov_w, cov_h)
        else:
            cov_bytes, cov_ext, cov_mtype, cov_w, cov_h = _prepare_illustration_bytes(
                chosen.raw_bytes,
                jpeg_quality=max(jpeg_quality, 85),
                fit_portrait=False,
            )
            _attach_cover_asset(cov_bytes, cov_ext, cov_mtype, cov_w, cov_h)
    elif extract_cover and page_count >= 1:
        sidecar = find_sidecar_cover_image(src)
        if sidecar is not None:
            cov_bytes, cov_w, cov_h = load_external_cover_bytes(
                sidecar,
                cover_size=cover_size,
                quality=max(jpeg_quality, 85),
            )
            _attach_cover_asset(cov_bytes, ".jpg", "image/jpeg", cov_w, cov_h)
        else:
            search_limit = min(cover_search_pages, page_count)
            for cand_idx in range(search_limit):
                cand_lines = lines_by_page.get(cand_idx, [])
                cand_text_len = sum(len(ln.text) for ln in cand_lines)
                cand_images = kept_images_by_page.get(cand_idx, [])

                if cand_images and cand_text_len <= 120:
                    best_cover = max(cand_images, key=_cover_candidate_score)
                    if best_cover.area_ratio >= 0.45:
                        cand_images.remove(best_cover)
                        if parsed_cover_size is not None:
                            cov_bytes, cov_w, cov_h = normalize_cover_bytes(
                                best_cover.raw_bytes,
                                parsed_cover_size,
                                quality=max(jpeg_quality, 85),
                            )
                            _attach_cover_asset(cov_bytes, ".jpg", "image/jpeg", cov_w, cov_h)
                        else:
                            cov_bytes, cov_ext, cov_mtype, cov_w, cov_h = (
                                _prepare_illustration_bytes(
                                    best_cover.raw_bytes,
                                    jpeg_quality=max(jpeg_quality, 85),
                                    fit_portrait=False,
                                )
                            )
                            _attach_cover_asset(cov_bytes, cov_ext, cov_mtype, cov_w, cov_h)
                        break

                starts_story = cand_text_len > 450 or any(
                    _NUMBERED_CHAPTER_RE.match(ln.text.strip()) for ln in cand_lines
                )
                if starts_story:
                    break

    chapter_counter = 0
    toc_chapter_counter = 0
    illus_counter = 0
    total_paragraphs = 0

    current_chapter: _ChapterDraft | None = None
    last_chapter_title: str | None = None
    continuing_after_illustration = False
    current_para = ""
    prev_line: _TextLine | None = None

    def _flush_paragraph() -> None:
        nonlocal current_para, current_chapter, total_paragraphs, continuing_after_illustration
        if current_para.strip():
            if current_chapter is None:
                if continuing_after_illustration and last_chapter_title is not None:
                    current_chapter = _ChapterDraft(title=last_chapter_title, in_toc=False)
                else:
                    current_chapter = _ChapterDraft(title=resolved_title, in_toc=True)
                continuing_after_illustration = False
            current_chapter.paragraphs.append(current_para.strip())
            total_paragraphs += 1
        current_para = ""

    def _flush_chapter() -> None:
        nonlocal current_chapter, chapter_counter, toc_chapter_counter, last_chapter_title
        _flush_paragraph()
        if current_chapter is None:
            return
        if not current_chapter.paragraphs and not current_chapter.title:
            current_chapter = None
            return
        chapter_counter += 1
        if current_chapter.in_toc:
            toc_chapter_counter += 1
            last_chapter_title = current_chapter.title
        item_id = f"ch_{chapter_counter:03d}"
        filename = f"chapter_{chapter_counter:03d}.xhtml"
        xhtml_bytes = _render_chapter_xhtml(
            current_chapter.title,
            current_chapter.paragraphs,
            anchor_id=item_id,
            show_heading=current_chapter.in_toc,
            language=language,
        )
        spine_sections.append(
            _SpineSection(
                item_id=item_id,
                filename=filename,
                title=current_chapter.title,
                xhtml_bytes=xhtml_bytes,
                in_toc=current_chapter.in_toc,
            )
        )
        current_chapter = None

    def _emit_illustrations(placements: list[_ImagePlacement]) -> None:
        nonlocal illus_counter, continuing_after_illustration
        _flush_paragraph()
        if current_chapter is not None and current_chapter.paragraphs:
            _flush_chapter()
            continuing_after_illustration = True
        for plc in placements:
            illus_counter += 1
            img_bytes, ext, media_type, img_w, img_h = _prepare_illustration_bytes(
                plc.raw_bytes,
                jpeg_quality=jpeg_quality,
                fit_portrait=fit_illustrations,
                target_size=illus_target_size,
            )
            img_id = f"img_{illus_counter:03d}"
            img_rel = f"images/illustration_{illus_counter:03d}{ext}"
            image_assets.append(
                _ImageAsset(
                    item_id=img_id,
                    filename=img_rel,
                    media_type=media_type,
                    data=img_bytes,
                )
            )
            sec_id = f"illus_{illus_counter:03d}"
            sec_title = f"Illustration {illus_counter}"
            spine_sections.append(
                _SpineSection(
                    item_id=sec_id,
                    filename=f"illustration_{illus_counter:03d}.xhtml",
                    title=sec_title,
                    xhtml_bytes=_render_illustration_xhtml(
                        sec_title, img_rel, img_w, img_h, language=language
                    ),
                    in_toc=False,
                    has_svg=True,
                )
            )

    for page_idx in range(page_count):
        page_lines = lines_by_page.get(page_idx, [])
        page_illus = kept_images_by_page.get(page_idx, [])

        # If a page holds full-page illustration(s) and no body text, emit dedicated page(s)
        if page_illus and not page_lines:
            _emit_illustrations(page_illus)
            prev_line = None
            continue

        for line in page_lines:
            if _is_chapter_heading(
                line,
                median_body_size=median_body_size,
                heading_size_ratio=heading_size_ratio,
            ):
                # Merge consecutive heading lines on the same page before body starts
                if (
                    current_chapter is not None
                    and current_chapter.in_toc
                    and not current_chapter.paragraphs
                    and not current_para
                    and prev_line is not None
                    and prev_line.page_idx == line.page_idx
                ):
                    current_chapter.title = f"{current_chapter.title} — {line.text}"
                else:
                    _flush_chapter()
                    current_chapter = _ChapterDraft(title=line.text, in_toc=True)
                    continuing_after_illustration = False
                prev_line = line
                continue

            if current_chapter is None:
                if continuing_after_illustration and last_chapter_title is not None:
                    current_chapter = _ChapterDraft(title=last_chapter_title, in_toc=False)
                else:
                    current_chapter = _ChapterDraft(title=resolved_title, in_toc=True)
                continuing_after_illustration = False

            # Decide whether this line starts a new paragraph
            start_new_para = False
            if not current_para:
                start_new_para = False
            elif prev_line is not None and prev_line.page_idx == line.page_idx:
                y_gap = line.y0 - prev_line.y1
                indented = (line.x0 - typical_left) >= 10.0
                short_prev_line = (
                    prev_line.text.endswith(_SENTENCE_END_CHARS)
                    and prev_line.x1 < typical_right * 0.85
                )
                if y_gap > median_line_height * paragraph_gap_ratio or indented or short_prev_line:
                    start_new_para = True
            elif prev_line is not None and prev_line.page_idx != line.page_idx:
                indented = (line.x0 - typical_left) >= 10.0
                ends_sentence = prev_line.text.endswith(_SENTENCE_END_CHARS)
                if indented or ends_sentence:
                    start_new_para = True

            if start_new_para:
                _flush_paragraph()

            current_para = _join_wrapped_text(current_para, line.text)
            prev_line = line

        # Emit any large illustrations that shared a page with text after the page's text
        if page_illus:
            _emit_illustrations(page_illus)
            prev_line = None

    _flush_chapter()

    if not spine_sections:
        # Ensure even an empty/image-less PDF yields a structurally valid minimal EPUB
        chapter_counter = 1
        toc_chapter_counter = 1
        spine_sections.append(
            _SpineSection(
                item_id="ch_001",
                filename="chapter_001.xhtml",
                title=resolved_title,
                xhtml_bytes=_render_chapter_xhtml(
                    resolved_title, [], anchor_id="ch_001", language=language
                ),
                in_toc=True,
            )
        )

    book_id = (
        identifier.strip()
        if identifier and identifier.strip()
        else f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'pingu-epubforge:{resolved_title}')}"
    )

    files: dict[str, bytes] = {
        "mimetype": EPUB_MIMETYPE_BYTES,
        "META-INF/container.xml": _render_container_xml(),
        "OEBPS/content.opf": _render_opf(
            title=resolved_title,
            author=resolved_author,
            language=language,
            book_id=book_id,
            sections=spine_sections,
            images=image_assets,
            date=resolved_date,
            publisher=publisher.strip() if publisher else None,
            description=description.strip() if description else None,
            subjects=subjects,
            series=series,
            series_index=series_index,
        ),
        "OEBPS/toc.ncx": _render_ncx(resolved_title, book_id, spine_sections),
        "OEBPS/nav.xhtml": _render_nav(resolved_title, spine_sections, language=language),
        "OEBPS/styles.css": _DEFAULT_CSS.encode("utf-8"),
    }
    for sec in spine_sections:
        files[f"OEBPS/{sec.filename}"] = sec.xhtml_bytes
    for img in image_assets:
        files[f"OEBPS/{img.filename}"] = img.data

    archive = EpubArchive(
        source_path=src,
        files=files,
        entries_meta=[],
        archive_size_bytes=0,
    )
    output_bytes = archive.write(dest, strip_os_junk=True)
    audit_after = audit_epub(dest)

    return PdfConvertReport(
        input_path=str(src),
        output_path=str(dest),
        title=resolved_title,
        author=resolved_author,
        language=language,
        page_count=page_count,
        chapter_count=toc_chapter_counter or chapter_counter,
        paragraph_count=total_paragraphs,
        illustrations_kept=illus_counter,
        images_discarded_repeated=discarded_repeated,
        images_discarded_small=discarded_small,
        output_bytes=output_bytes,
        audit_after=audit_after,
        has_cover=has_cover,
        cover_dimensions=cover_dimensions,
    )
