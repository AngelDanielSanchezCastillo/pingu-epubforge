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
    DEFAULT_ILLUSTRATION_SCREEN_SIZE,
    find_sidecar_cover_image,
    fit_illustration_bytes,
    load_external_cover_bytes,
    normalize_cover_bytes,
    parse_cover_size,
    render_centered_svg_page_xhtml,
    render_cover_xhtml,
    rotate_landscape_image,
)
from pingu_epubforge.core.epub_io import EPUB_MIMETYPE_BYTES, EpubArchive
from pingu_epubforge.core.models import (
    LandscapeRotateMode,
    PdfConvertReport,
    TocPageMode,
    TrackingMode,
)
from pingu_epubforge.core.toc_utils import (
    FRONTMATTER_CSS,
    ChapterTarget,
    InlineTocEntry,
    is_inline_toc_heading,
    is_toc_entry_line,
    link_toc_entries,
    parse_toc_entry_line,
    render_inline_toc_html,
    render_standalone_toc_xhtml,
    render_title_page_xhtml,
    resolve_toc_title,
)
from pingu_epubforge.tools.auditor import audit_epub

_NUMBERED_CHAPTER_RE = re.compile(
    r"^(?:chapter|cap[íi]tulo|part|parte|book|libro|act|acto|volume|volumen)"
    r"\s+(?:[0-9]+|[ivxlcdm]+)\b.{0,80}$",
    re.IGNORECASE,
)
_STANDALONE_SECTION_RE = re.compile(
    r"^(?:prologue|pr[óo]logo|epilogue|ep[íi]logo|interlude|interludio|"
    r"afterword|postfacio|preface|prefacio|appendix|ap[ée]ndice|"
    r"introduction|introducci[óo]n|extra)"
    r"(?:\s+(?:[0-9]+|[ivxlcdm]+))?(?:\s*[:\-—].{0,70})?$",
    re.IGNORECASE,
)
_SENTENCE_END_CHARS = (".", "!", "?", "…", '"', "”", "»", "’", "'", ")", "]")
_PDF_DATE_RE = re.compile(r"(?:D:)?(\d{4})(\d{2})?(\d{2})?")
_EMAIL_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SINGLE_LETTER_WORDS = frozenset({"a", "e", "o", "u", "y", "i"})
_TRACKED_RUN_RE = re.compile(r"(?<![^\W\d_])([^\W\d_](?: [^\W\d_]){2,})(?![^\W\d_])")
_TWO_LETTER_TRACKED_RE = re.compile(r"^([^\W\d_]) ([^\W\d_])$")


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


_DEFAULT_CSS = (
    """\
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
p.tracked {
  letter-spacing: 0.22em;
  text-indent: 0;
}
"""
    + FRONTMATTER_CSS
)

# XML 1.0 forbids ASCII control characters except TAB (0x09), LF (0x0A), and CR (0x0D).
_XML_FORBIDDEN_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _sanitize_xml_text(text: str) -> str:
    """Strip XML 1.0 forbidden control characters that PyMuPDF may emit from PDF fonts."""
    return _XML_FORBIDDEN_CTRL_RE.sub("", text)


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
    is_italic: bool = False
    is_tracked: bool = False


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


@dataclass(frozen=True)
class _TrackedParagraph:
    """Normalized wide-tracked line rendered with CSS ``letter-spacing``."""

    text: str


@dataclass
class _InlineTocBlock:
    """Reconstructed printed Table of Contents block within a chapter."""

    heading: str | None
    entries: list[InlineTocEntry]


@dataclass
class _ChapterDraft:
    """Mutable draft accumulating reconstructed blocks for a single chapter."""

    title: str
    blocks: list[str | _TrackedParagraph | _InlineTocBlock] = field(default_factory=list)
    in_toc: bool = True
    from_heading: bool = False
    show_heading: bool | None = None
    heading_is_bold: bool | None = None
    heading_is_italic: bool = False
    heading_is_tracked: bool = False


@dataclass
class _PendingChapter:
    """Chapter draft awaiting final XHTML rendering once all chapter targets are known."""

    item_id: str
    filename: str
    draft: _ChapterDraft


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
    fit_portrait: bool = False,
    rotate_landscape: LandscapeRotateMode = LandscapeRotateMode.NONE,
    target_size: tuple[int, int] = DEFAULT_ILLUSTRATION_SCREEN_SIZE,
) -> tuple[bytes, str, str, int, int]:
    """Normalize an extracted illustration to JPEG (or PNG if transparent) with dimensions.

    When ``rotate_landscape`` is ``ccw`` or ``cw``, genuinely landscape illustrations
    (``width / height >= 1.15``) are physically rotated 90 degrees so they fill portrait
    e-reader screens (Kindle/Kobo) when turned sideways. By default (``fit_portrait=False``),
    preserves the uncropped aspect ratio; when ``fit_portrait=True``, portrait illustrations
    close to the ``3:4`` screen standard (``1500x2000``) are gently fitted to that ratio.

    Returns:
        ``(encoded_bytes, extension, media_type, width, height)``.
    """
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.load()
            has_alpha = _has_real_transparency(img)
            working_img, was_rotated = rotate_landscape_image(img, rotate_landscape)

            if has_alpha:
                buf = io.BytesIO()
                working_img.save(buf, format="PNG", optimize=True)
                return buf.getvalue(), ".png", "image/png", working_img.size[0], working_img.size[1]

            if fit_portrait:
                fit_input = raw_bytes
                if was_rotated:
                    tmp_buf = io.BytesIO()
                    rgb_rot = (
                        working_img.convert("RGB") if working_img.mode != "RGB" else working_img
                    )
                    rgb_rot.save(
                        tmp_buf,
                        format="PNG",
                        optimize=False,
                    )
                    fit_input = tmp_buf.getvalue()
                fitted_bytes, fw, fh, _ = fit_illustration_bytes(
                    fit_input,
                    target_size=target_size,
                    quality=jpeg_quality,
                )
                return fitted_bytes, ".jpg", "image/jpeg", fw, fh

            rgb = working_img.convert("RGB") if working_img.mode != "RGB" else working_img
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=jpeg_quality, optimize=True, progressive=False)
            return buf.getvalue(), ".jpg", "image/jpeg", rgb.size[0], rgb.size[1]
    except (UnidentifiedImageError, OSError):
        return raw_bytes, ".jpg", "image/jpeg", 1500, 2000


def _collapse_tracked_run(run: str) -> tuple[str, bool]:
    """Collapse a single-spaced sequence of single Unicode letters caused by wide tracking.

    Returns ``(text, collapsed)`` while protecting valid single-letter words (e.g. Spanish
    ``y``, ``o``, ``a``, ``e``, ``u``; English ``I``, ``a``) and short uppercase initials
    (e.g. ``J K``, ``J R R``).
    """
    letters = run.split(" ")
    if len(letters) < 3:
        return run, False

    if all(ch.lower() in _SINGLE_LETTER_WORDS for ch in letters):
        return run, False

    if all(ch.isupper() for ch in letters):
        # Require >= 4 letters for all-caps tracked runs to protect 2-3 letter initials/acronyms.
        if len(letters) < 4:
            return run, False
        return "".join(letters), True

    # Mixed-case or lowercase run: preserve word boundary on lower->Upper transitions
    # when at least 2 tracked letters exist on each side (e.g. "B e t a R e a d e r").
    out: list[str] = []
    n = len(letters)
    for idx, ch in enumerate(letters):
        if (
            idx >= 2
            and (n - idx) >= 2
            and letters[idx - 1].islower()
            and ch.isupper()
            and letters[idx + 1].islower()
        ):
            out.append(" ")
        out.append(ch)
    return "".join(out), True


def _normalize_tracked_text_with_flag(text: str) -> tuple[str, bool]:
    """Normalize wide letter-spaced (tracked) text while preserving normal prose & initials.

    Returns ``(normalized_text, was_tracked)``.
    """
    if not text or " " not in text:
        return text.strip(), False

    raw_segments = re.split(r" {2,}", text.strip())
    processed: list[str] = []
    any_tracked = False

    for seg in raw_segments:
        seg_tracked = False

        def _replace(match: re.Match[str]) -> str:
            nonlocal seg_tracked
            collapsed, changed = _collapse_tracked_run(match.group(1))
            if changed:
                seg_tracked = True
            return collapsed

        updated = _TRACKED_RUN_RE.sub(_replace, seg)
        if seg_tracked:
            any_tracked = True
        processed.append(updated)

    # On lines that already contain a confirmed tracked run, also collapse 2-letter tracked
    # segments (e.g. "e n", "d e", "o f") separated by multi-space word gaps.
    if any_tracked and len(processed) > 1:
        refined: list[str] = []
        for seg in processed:
            pair = _TWO_LETTER_TRACKED_RE.match(seg.strip())
            if pair is not None:
                c1, c2 = pair.group(1), pair.group(2)
                if c1.lower() not in _SINGLE_LETTER_WORDS or c2.lower() not in _SINGLE_LETTER_WORDS:
                    refined.append(f"{c1}{c2}")
                    continue
            refined.append(seg)
        processed = refined

    return re.sub(r"\s+", " ", " ".join(processed)).strip(), any_tracked


def _normalize_tracked_text(text: str) -> str:
    """Normalize wide letter-spaced (tracked) text while preserving normal prose & initials."""
    normalized, _ = _normalize_tracked_text_with_flag(text)
    return normalized


def _apply_tracking_mode(raw_text: str, tracking: TrackingMode) -> tuple[str, bool]:
    """Apply ``tracking`` mode to a reconstructed visual line, returning ``(text, use_css)``."""
    if tracking is TrackingMode.KEEP:
        return re.sub(r"\s+", " ", raw_text).strip(), False
    normalized, was_tracked = _normalize_tracked_text_with_flag(raw_text)
    return normalized, (was_tracked and tracking is TrackingMode.CSS)


def _same_visual_line(a: _TextLine, b: _TextLine) -> bool:
    """Return ``True`` if two fragments share the same visual line without vertical stacking."""
    h_a = max(1.0, a.y1 - a.y0)
    h_b = max(1.0, b.y1 - b.y0)
    min_h = min(h_a, h_b)

    overlap_y = min(a.y1, b.y1) - max(a.y0, b.y0)
    if overlap_y / min_h < 0.50:
        return False

    cy_a = (a.y0 + a.y1) / 2.0
    cy_b = (b.y0 + b.y1) / 2.0
    if abs(cy_a - cy_b) > 0.45 * min_h:
        return False

    # Prevent merging stacked lines (e.g. small label directly above larger text) that overlap
    # horizontally; allow tiny negative kerning overlaps between adjacent fragments.
    left, right = (a, b) if a.x0 <= b.x0 else (b, a)
    ref_size = max(1.0, min(left.font_size, right.font_size))
    return right.x0 >= left.x1 - 0.35 * ref_size


def _merge_visual_line_fragments(
    fragments: list[_TextLine],
    *,
    tracking: TrackingMode = TrackingMode.CSS,
) -> list[_TextLine]:
    """Group and merge horizontal fragments sharing the same visual line, left to right."""
    if not fragments:
        return []

    ordered = sorted(fragments, key=lambda ln: ((ln.y0 + ln.y1) / 2.0, ln.x0))
    clusters: list[list[_TextLine]] = []

    for frag in ordered:
        placed = False
        for cluster in reversed(clusters):
            if all(_same_visual_line(existing, frag) for existing in cluster):
                cluster.append(frag)
                placed = True
                break
        if not placed:
            clusters.append([frag])

    merged: list[_TextLine] = []
    for cluster in clusters:
        cluster.sort(key=lambda ln: ln.x0)
        if len(cluster) == 1:
            only = cluster[0]
            cleaned, use_css = _apply_tracking_mode(only.text, tracking)
            if cleaned:
                merged.append(
                    _TextLine(
                        page_idx=only.page_idx,
                        x0=only.x0,
                        y0=only.y0,
                        x1=only.x1,
                        y1=only.y1,
                        text=cleaned,
                        font_size=only.font_size,
                        is_bold=only.is_bold,
                        is_italic=only.is_italic,
                        is_tracked=use_css,
                    )
                )
            continue

        # Detect single-character tracked clusters so wide inter-word gaps stay distinguishable.
        single_char_count = sum(1 for item in cluster if len(item.text.strip()) == 1)
        is_tracked_cluster = single_char_count >= 3 and (single_char_count / len(cluster)) >= 0.6
        positive_gaps = [
            curr.x0 - prev.x1
            for prev, curr in zip(cluster, cluster[1:], strict=False)
            if (curr.x0 - prev.x1) > 0.0
        ]
        median_gap = statistics.median(positive_gaps) if positive_gaps else 0.0

        pieces: list[str] = [cluster[0].text]
        for prev, curr in zip(cluster, cluster[1:], strict=False):
            dx = curr.x0 - prev.x1
            ref_size = max(1.0, min(prev.font_size, curr.font_size))
            if prev.text.endswith(" ") or curr.text.startswith(" ") or dx <= ref_size * 0.18:
                sep = ""
            elif is_tracked_cluster and median_gap > 0.0 and dx >= median_gap * 1.65:
                sep = "  "
            else:
                sep = " "
            pieces.append(sep)
            pieces.append(curr.text)

        merged_text, use_css = _apply_tracking_mode("".join(pieces), tracking)
        if not merged_text:
            continue

        total_weight = sum(max(1, len(item.text.strip())) for item in cluster)
        avg_font_size = (
            sum(item.font_size * max(1, len(item.text.strip())) for item in cluster) / total_weight
        )
        bold_weight = sum(max(1, len(item.text.strip())) for item in cluster if item.is_bold)
        italic_weight = sum(max(1, len(item.text.strip())) for item in cluster if item.is_italic)
        merged.append(
            _TextLine(
                page_idx=cluster[0].page_idx,
                x0=min(item.x0 for item in cluster),
                y0=min(item.y0 for item in cluster),
                x1=max(item.x1 for item in cluster),
                y1=max(item.y1 for item in cluster),
                text=merged_text,
                font_size=avg_font_size,
                is_bold=(bold_weight / total_weight) >= 0.6,
                is_italic=(italic_weight / total_weight) >= 0.6,
                is_tracked=use_css,
            )
        )

    merged.sort(key=lambda ln: (round(ln.y0, 1), ln.x0))
    return merged


def _extract_page_lines(
    page: Any,
    page_idx: int,
    *,
    margin_top_ratio: float,
    margin_bottom_ratio: float,
    margin_left_ratio: float,
    margin_right_ratio: float,
    tracking: TrackingMode = TrackingMode.CSS,
) -> list[_TextLine]:
    """Extract cropped visual text lines and typography metrics from a PDF page."""
    rect = page.rect
    page_w = float(rect.width)
    page_h = float(rect.height)
    crop_top = page_h * margin_top_ratio
    crop_bottom = page_h * (1.0 - margin_bottom_ratio)
    crop_left = page_w * margin_left_ratio
    crop_right = page_w * (1.0 - margin_right_ratio)

    text_dict = page.get_text("dict")
    raw_fragments: list[_TextLine] = []

    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            line_bbox = line.get("bbox")
            if not line_bbox or len(line_bbox) != 4:
                continue

            parts: list[str] = []
            weighted_size = 0.0
            total_chars = 0
            bold_chars = 0
            italic_chars = 0
            vis_x0: float | None = None
            vis_y0: float | None = None
            vis_x1: float | None = None
            vis_y1: float | None = None

            for span in line.get("spans", []):
                span_text = _sanitize_xml_text(str(span.get("text", "")))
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
                    if (flags & 2) or "italic" in font_name or "oblique" in font_name:
                        italic_chars += stripped_len
                    sbbox = span.get("bbox")
                    if sbbox and len(sbbox) == 4:
                        sx0, sy0, sx1, sy1 = (float(v) for v in sbbox)
                        vis_x0 = sx0 if vis_x0 is None else min(vis_x0, sx0)
                        vis_y0 = sy0 if vis_y0 is None else min(vis_y0, sy0)
                        vis_x1 = sx1 if vis_x1 is None else max(vis_x1, sx1)
                        vis_y1 = sy1 if vis_y1 is None else max(vis_y1, sy1)

            full_text = "".join(parts).strip()
            if not full_text or total_chars == 0:
                continue

            if (
                vis_x0 is not None
                and vis_y0 is not None
                and vis_x1 is not None
                and vis_y1 is not None
            ):
                x0, y0, x1, y1 = vis_x0, vis_y0, vis_x1, vis_y1
            else:
                x0, y0, x1, y1 = (float(v) for v in line_bbox)

            cy = (y0 + y1) / 2.0
            if cy < crop_top or cy > crop_bottom or x1 < crop_left or x0 > crop_right:
                continue

            raw_fragments.append(
                _TextLine(
                    page_idx=page_idx,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    text=full_text,
                    font_size=weighted_size / total_chars,
                    is_bold=(bold_chars / total_chars) >= 0.6,
                    is_italic=(italic_chars / total_chars) >= 0.6,
                )
            )

    return _merge_visual_line_fragments(raw_fragments, tracking=tracking)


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
    if is_toc_entry_line(text):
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
    blocks: Sequence[str | _TrackedParagraph | _InlineTocBlock],
    *,
    anchor_id: str,
    show_heading: bool = True,
    language: str = "en",
) -> bytes:
    """Render a clean reflowable EPUB 3.0 XHTML5 chapter document."""
    body_parts: list[str] = []
    for block in blocks:
        if isinstance(block, _InlineTocBlock):
            body_parts.append(render_inline_toc_html(block.entries, heading=block.heading))
        elif isinstance(block, _TrackedParagraph):
            body_parts.append(f'  <p class="tracked">{escape(block.text)}</p>')
        else:
            body_parts.append(f"  <p>{escape(block)}</p>")
    p_html = "\n".join(body_parts)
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


def _render_nav(
    title: str,
    sections: list[_SpineSection],
    *,
    language: str = "en",
    toc_heading: str = "Table of Contents",
    landmarks: Sequence[tuple[str, str, str]] = (),
) -> bytes:
    """Render strict EPUB 3.0 ``nav.xhtml`` with optional semantic landmarks."""
    toc_sections = [s for s in sections if s.in_toc] or sections[:1]
    items = "\n".join(
        f'        <li><a href="{escape(sec.filename)}">{escape(sec.title)}</a></li>'
        for sec in toc_sections
    )
    landmarks_block = ""
    if landmarks:
        lm_items = "\n".join(
            f'        <li><a epub:type="{escape(lm_type)}" href="{escape(href)}">'
            f"{escape(label)}</a></li>"
            for lm_type, href, label in landmarks
        )
        landmarks_block = (
            '\n  <nav epub:type="landmarks" id="landmarks">\n'
            "    <h2>Landmarks</h2>\n"
            "    <ol>\n"
            f"{lm_items}\n"
            "    </ol>\n"
            "  </nav>"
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
        f"    <h1>{escape(toc_heading)}</h1>\n"
        "    <ol>\n"
        f"{items}\n"
        "    </ol>\n"
        "  </nav>"
        f"{landmarks_block}\n"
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
    fit_illustrations: bool = False,
    rotate_landscape: LandscapeRotateMode | str = LandscapeRotateMode.NONE,
    toc_page: TocPageMode | str = TocPageMode.STANDALONE,
    toc_title: str | None = None,
    title_page: bool = True,
    rebuild_inline_toc: bool | None = None,
    tracking: TrackingMode | str = TrackingMode.CSS,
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
    try:
        resolved_tracking = TrackingMode(tracking)
    except ValueError as exc:
        valid_modes = ", ".join(m.value for m in TrackingMode)
        raise ValueError(
            f"Invalid tracking mode {tracking!r}; expected one of: {valid_modes}."
        ) from exc
    try:
        resolved_toc_page = TocPageMode(toc_page)
    except ValueError as exc:
        valid_toc_modes = ", ".join(m.value for m in TocPageMode)
        raise ValueError(
            f"Invalid toc_page mode {toc_page!r}; expected one of: {valid_toc_modes}."
        ) from exc
    try:
        resolved_rotate_landscape = LandscapeRotateMode(rotate_landscape)
    except ValueError as exc:
        valid_rot_modes = ", ".join(m.value for m in LandscapeRotateMode)
        raise ValueError(
            f"Invalid rotate_landscape mode {rotate_landscape!r}; "
            f"expected one of: {valid_rot_modes}."
        ) from exc
    if rebuild_inline_toc is not None:
        resolved_toc_page = TocPageMode.INLINE if rebuild_inline_toc else TocPageMode.NONE
    detect_printed_toc = resolved_toc_page in {TocPageMode.STANDALONE, TocPageMode.INLINE}
    parsed_cover_size = parse_cover_size(cover_size)
    illus_target_size = DEFAULT_ILLUSTRATION_SCREEN_SIZE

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
                tracking=resolved_tracking,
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
    pending_spine: list[_SpineSection | _PendingChapter] = []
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
        pending_spine.append(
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
    current_para_tracked = False
    prev_line: _TextLine | None = None
    pending_toc_entries: list[InlineTocEntry] = []
    pending_toc_lines: list[_TextLine] = []

    def _ensure_current_chapter() -> _ChapterDraft:
        nonlocal current_chapter, continuing_after_illustration
        if current_chapter is None:
            if continuing_after_illustration and last_chapter_title is not None:
                current_chapter = _ChapterDraft(title=last_chapter_title, in_toc=False)
            else:
                current_chapter = _ChapterDraft(title=resolved_title, in_toc=True)
            continuing_after_illustration = False
        return current_chapter

    def _flush_paragraph() -> None:
        nonlocal current_para, current_para_tracked, total_paragraphs
        cleaned = current_para.strip()
        if cleaned:
            chapter = _ensure_current_chapter()
            if current_para_tracked:
                chapter.blocks.append(_TrackedParagraph(text=cleaned))
            else:
                chapter.blocks.append(cleaned)
            total_paragraphs += 1
        current_para = ""
        current_para_tracked = False

    def _append_body_line(line: _TextLine) -> None:
        nonlocal current_para, current_para_tracked, prev_line
        _ensure_current_chapter()

        start_new_para = False
        if not current_para:
            start_new_para = False
        elif prev_line is not None and prev_line.page_idx == line.page_idx:
            y_gap = line.y0 - prev_line.y1
            indented = (line.x0 - typical_left) >= 10.0
            short_prev_line = (
                prev_line.text.endswith(_SENTENCE_END_CHARS) and prev_line.x1 < typical_right * 0.85
            )
            font_ratio = max(line.font_size, prev_line.font_size) / max(
                1.0, min(line.font_size, prev_line.font_size)
            )
            font_change = font_ratio >= 1.35
            tracking_change = line.is_tracked != prev_line.is_tracked
            if (
                y_gap > median_line_height * paragraph_gap_ratio
                or indented
                or short_prev_line
                or font_change
                or tracking_change
            ):
                start_new_para = True
        elif prev_line is not None and prev_line.page_idx != line.page_idx:
            indented = (line.x0 - typical_left) >= 10.0
            ends_sentence = prev_line.text.endswith(_SENTENCE_END_CHARS)
            if indented or ends_sentence or line.is_tracked != prev_line.is_tracked:
                start_new_para = True

        if start_new_para:
            _flush_paragraph()

        if not current_para:
            current_para_tracked = line.is_tracked
        else:
            current_para_tracked = current_para_tracked and line.is_tracked

        current_para = _join_wrapped_text(current_para, line.text)
        prev_line = line

    def _flush_pending_toc() -> None:
        nonlocal current_para, total_paragraphs, prev_line
        if not pending_toc_entries:
            return
        entries = list(pending_toc_entries)
        raw_lines = list(pending_toc_lines)
        pending_toc_entries.clear()
        pending_toc_lines.clear()

        if len(entries) >= 2:
            toc_heading: str | None = None
            if current_para.strip() and is_inline_toc_heading(current_para):
                toc_heading = current_para.strip().rstrip(":").strip()
                current_para = ""
            else:
                _flush_paragraph()
                if (
                    current_chapter is not None
                    and current_chapter.blocks
                    and isinstance(current_chapter.blocks[-1], str)
                    and is_inline_toc_heading(current_chapter.blocks[-1])
                ):
                    popped = current_chapter.blocks.pop()
                    assert isinstance(popped, str)
                    toc_heading = popped.rstrip(":").strip()
                    total_paragraphs = max(0, total_paragraphs - 1)
            chapter = _ensure_current_chapter()
            chapter.blocks.append(_InlineTocBlock(heading=toc_heading, entries=entries))
            prev_line = None
        else:
            # Isolated single line: replay through normal paragraph flow (never misclassify).
            for raw_line in raw_lines:
                _append_body_line(raw_line)

    def _flush_chapter() -> None:
        nonlocal current_chapter, chapter_counter, toc_chapter_counter, last_chapter_title
        _flush_pending_toc()
        _flush_paragraph()
        if current_chapter is None:
            return
        if not current_chapter.blocks and not current_chapter.title:
            current_chapter = None
            return
        chapter_counter += 1
        if current_chapter.in_toc:
            toc_chapter_counter += 1
            last_chapter_title = current_chapter.title
        item_id = f"ch_{chapter_counter:03d}"
        filename = f"chapter_{chapter_counter:03d}.xhtml"
        pending_spine.append(
            _PendingChapter(
                item_id=item_id,
                filename=filename,
                draft=current_chapter,
            )
        )
        current_chapter = None

    def _emit_illustrations(placements: list[_ImagePlacement]) -> None:
        nonlocal illus_counter, continuing_after_illustration
        _flush_pending_toc()
        _flush_paragraph()
        if current_chapter is not None and current_chapter.blocks:
            _flush_chapter()
            continuing_after_illustration = True
        for plc in placements:
            illus_counter += 1
            img_bytes, ext, media_type, img_w, img_h = _prepare_illustration_bytes(
                plc.raw_bytes,
                jpeg_quality=jpeg_quality,
                fit_portrait=fit_illustrations,
                rotate_landscape=resolved_rotate_landscape,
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
            pending_spine.append(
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
            if detect_printed_toc:
                toc_entry = parse_toc_entry_line(line.text)
                if toc_entry is not None:
                    pending_toc_entries.append(toc_entry)
                    pending_toc_lines.append(line)
                    continue
                if pending_toc_entries:
                    _flush_pending_toc()

            if _is_chapter_heading(
                line,
                median_body_size=median_body_size,
                heading_size_ratio=heading_size_ratio,
            ):
                # Merge consecutive heading lines on the same page before body starts
                if (
                    current_chapter is not None
                    and current_chapter.in_toc
                    and not current_chapter.blocks
                    and not current_para
                    and prev_line is not None
                    and prev_line.page_idx == line.page_idx
                ):
                    current_chapter.title = f"{current_chapter.title} — {line.text}"
                else:
                    _flush_chapter()
                    current_chapter = _ChapterDraft(
                        title=line.text,
                        in_toc=True,
                        from_heading=True,
                        heading_is_bold=line.is_bold,
                        heading_is_italic=line.is_italic,
                        heading_is_tracked=line.is_tracked,
                    )
                    continuing_after_illustration = False
                prev_line = line
                continue

            _append_body_line(line)

        # Emit any large illustrations that shared a page with text after the page's text
        if page_illus:
            _emit_illustrations(page_illus)
            prev_line = None

    _flush_chapter()

    # Optional front-matter title page extraction & standalone/inline TOC assembly
    has_title_page = False
    title_page_section: _SpineSection | None = None
    toc_page_section: _SpineSection | None = None
    toc_page_source = "none"
    toc_page_title: str | None = None
    toc_title_fallback_used = False
    inline_toc_blocks_rebuilt = 0
    inline_toc_entries_linked = 0

    first_pending_chapter: _PendingChapter | None = next(
        (item for item in pending_spine if isinstance(item, _PendingChapter)),
        None,
    )
    title_display = resolved_title
    title_is_bold: bool | None = None
    title_is_italic = False
    title_is_tracked = False

    if (
        title_page
        and first_pending_chapter is not None
        and first_pending_chapter.draft.in_toc
        and first_pending_chapter.draft.from_heading
        and not _NUMBERED_CHAPTER_RE.match(first_pending_chapter.draft.title.strip())
        and not _STANDALONE_SECTION_RE.match(first_pending_chapter.draft.title.strip())
    ):
        has_embedded_toc = any(
            isinstance(blk, _InlineTocBlock) for blk in first_pending_chapter.draft.blocks
        )
        matches_book_title = (
            re.sub(r"\W+", " ", first_pending_chapter.draft.title.casefold()).strip()
            == re.sub(r"\W+", " ", resolved_title.casefold()).strip()
        )
        if has_embedded_toc or matches_book_title:
            if not (title and title.strip()):
                title_display = first_pending_chapter.draft.title
            title_is_bold = first_pending_chapter.draft.heading_is_bold
            title_is_italic = first_pending_chapter.draft.heading_is_italic
            title_is_tracked = first_pending_chapter.draft.heading_is_tracked
            # Avoid duplicating the book title above remaining front-matter/credits text.
            first_pending_chapter.draft.in_toc = False
            first_pending_chapter.draft.show_heading = False

    # Prevent implicit fallback preambles (text before the first real chapter heading) from
    # stamping a duplicate <h1>{Book Title}</h1> or polluting contents.xhtml when title_page=True.
    if title_page:
        has_real_chapters = any(
            isinstance(item, _PendingChapter) and item.draft.from_heading and item.draft.in_toc
            for item in pending_spine
        )
        for item in pending_spine:
            if (
                isinstance(item, _PendingChapter)
                and not item.draft.from_heading
                and item.draft.in_toc
            ):
                item.draft.show_heading = False
                if has_real_chapters:
                    item.draft.in_toc = False

    extracted_toc_block: _InlineTocBlock | None = None
    if resolved_toc_page is TocPageMode.STANDALONE:
        for item in list(pending_spine):
            if not isinstance(item, _PendingChapter):
                continue
            for blk_idx, blk in enumerate(item.draft.blocks):
                if isinstance(blk, _InlineTocBlock):
                    extracted_toc_block = blk
                    del item.draft.blocks[blk_idx]
                    if not item.draft.blocks and not item.draft.in_toc:
                        pending_spine.remove(item)
                    break
            if extracted_toc_block is not None:
                break

    # Finalize target list from all real TOC-eligible chapters
    chapter_targets = [
        ChapterTarget(title=entry.draft.title, href=entry.filename)
        for entry in pending_spine
        if isinstance(entry, _PendingChapter) and entry.draft.in_toc
    ]

    if title_page and pending_spine:
        title_page_section = _SpineSection(
            item_id="titlepage",
            filename="titlepage.xhtml",
            title=title_display,
            xhtml_bytes=render_title_page_xhtml(
                title_display,
                author=resolved_author,
                series=series,
                series_index=series_index,
                language=language,
                css_href="styles.css",
                is_bold=title_is_bold,
                is_italic=title_is_italic,
                is_tracked=title_is_tracked,
                epub3=True,
            ),
            in_toc=False,
        )
        has_title_page = True

    if resolved_toc_page is TocPageMode.STANDALONE:
        if extracted_toc_block is not None:
            linked_entries, linked_cnt = link_toc_entries(
                extracted_toc_block.entries, chapter_targets
            )
            final_toc_title, toc_title_fallback_used = resolve_toc_title(
                toc_title, extracted_toc_block.heading, language
            )
            toc_page_title = final_toc_title
            toc_page_source = "printed"
            inline_toc_blocks_rebuilt = 1
            inline_toc_entries_linked = linked_cnt
            toc_page_section = _SpineSection(
                item_id="contents",
                filename="contents.xhtml",
                title=final_toc_title,
                xhtml_bytes=render_standalone_toc_xhtml(
                    final_toc_title,
                    linked_entries,
                    language=language,
                    css_href="styles.css",
                    epub3=True,
                ),
                in_toc=False,
            )
        elif chapter_targets:
            generated_entries = [
                InlineTocEntry(label=target.title, href=target.href) for target in chapter_targets
            ]
            final_toc_title, toc_title_fallback_used = resolve_toc_title(toc_title, None, language)
            toc_page_title = final_toc_title
            toc_page_source = "generated"
            inline_toc_blocks_rebuilt = 1
            inline_toc_entries_linked = len(generated_entries)
            toc_page_section = _SpineSection(
                item_id="contents",
                filename="contents.xhtml",
                title=final_toc_title,
                xhtml_bytes=render_standalone_toc_xhtml(
                    final_toc_title,
                    generated_entries,
                    language=language,
                    css_href="styles.css",
                    epub3=True,
                ),
                in_toc=False,
            )

    spine_sections: list[_SpineSection] = []
    inserted_frontmatter = False

    def _emit_frontmatter_pages() -> None:
        nonlocal inserted_frontmatter
        if inserted_frontmatter:
            return
        if title_page_section is not None:
            spine_sections.append(title_page_section)
        if toc_page_section is not None:
            spine_sections.append(toc_page_section)
        inserted_frontmatter = True

    for entry in pending_spine:
        if isinstance(entry, _SpineSection):
            spine_sections.append(entry)
            if entry.item_id == "cover":
                _emit_frontmatter_pages()
            continue

        _emit_frontmatter_pages()
        eligible_targets = [t for t in chapter_targets if t.href != entry.filename]
        resolved_blocks: list[str | _TrackedParagraph | _InlineTocBlock] = []
        for blk in entry.draft.blocks:
            if isinstance(blk, _InlineTocBlock):
                linked_entries, linked_cnt = link_toc_entries(blk.entries, eligible_targets)
                inline_heading = blk.heading
                if toc_title and toc_title.strip():
                    inline_heading = toc_title.strip()
                elif not inline_heading:
                    inline_heading, toc_title_fallback_used = resolve_toc_title(
                        None, None, language
                    )
                if toc_page_section is None:
                    toc_page_title = inline_heading
                    toc_page_source = "inline"
                inline_toc_blocks_rebuilt += 1
                inline_toc_entries_linked += linked_cnt
                resolved_blocks.append(
                    _InlineTocBlock(heading=inline_heading, entries=linked_entries)
                )
            else:
                resolved_blocks.append(blk)

        render_show_heading = (
            entry.draft.show_heading if entry.draft.show_heading is not None else entry.draft.in_toc
        )
        xhtml_bytes = _render_chapter_xhtml(
            entry.draft.title,
            resolved_blocks,
            anchor_id=entry.item_id,
            show_heading=render_show_heading,
            language=language,
        )
        spine_sections.append(
            _SpineSection(
                item_id=entry.item_id,
                filename=entry.filename,
                title=entry.draft.title,
                xhtml_bytes=xhtml_bytes,
                in_toc=entry.draft.in_toc,
            )
        )

    _emit_frontmatter_pages()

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

    landmarks: list[tuple[str, str, str]] = []
    if has_cover:
        landmarks.append(("cover", "cover.xhtml", "Cover"))
    if title_page_section is not None:
        landmarks.append(("titlepage", title_page_section.filename, title_page_section.title))
    if toc_page_section is not None:
        landmarks.append(("toc", toc_page_section.filename, toc_page_section.title))

    nav_toc_heading = toc_page_title or resolve_toc_title(toc_title, None, language)[0]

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
        "OEBPS/nav.xhtml": _render_nav(
            resolved_title,
            spine_sections,
            language=language,
            toc_heading=nav_toc_heading,
            landmarks=landmarks,
        ),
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

    final_chapter_count = sum(1 for s in spine_sections if s.in_toc) or (
        toc_chapter_counter or chapter_counter
    )

    return PdfConvertReport(
        input_path=str(src),
        output_path=str(dest),
        title=resolved_title,
        author=resolved_author,
        language=language,
        page_count=page_count,
        chapter_count=final_chapter_count,
        paragraph_count=total_paragraphs,
        illustrations_kept=illus_counter,
        images_discarded_repeated=discarded_repeated,
        images_discarded_small=discarded_small,
        output_bytes=output_bytes,
        audit_after=audit_after,
        has_cover=has_cover,
        cover_dimensions=cover_dimensions,
        has_title_page=has_title_page,
        toc_page_source=toc_page_source,
        toc_page_title=toc_page_title,
        toc_title_fallback_used=toc_title_fallback_used,
        inline_toc_blocks_rebuilt=inline_toc_blocks_rebuilt,
        inline_toc_entries_linked=inline_toc_entries_linked,
    )
