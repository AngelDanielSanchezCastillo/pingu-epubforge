"""EPUB cover detection, standard aspect-ratio normalization, and OPF metadata sync.

Follows the Amazon KDP / Send to Kindle and Apple Books bookshelf standard:
- Default target size: ``1600x2560`` (1:1.6 portrait aspect ratio, ``height / width = 1.6``).
- Ensures both EPUB 2 (``<meta name="cover" content="..."/>``) and EPUB 3
  (``properties="cover-image"``) declarations are present in ``content.opf``.
- Supports custom sizes (``WxH``), presets (``kindle``, ``apple``, ``kobo``), or
  opt-out (``keep`` / ``none``) so users retain full control.
"""

from __future__ import annotations

import io
import posixpath
import re
from pathlib import Path
from xml.sax.saxutils import escape

from lxml import etree
from PIL import Image, UnidentifiedImageError

from pingu_epubforge.core.epub_io import EpubArchive
from pingu_epubforge.core.models import LandscapeRotateMode
from pingu_epubforge.core.xml_utils import (
    OPF_NS,
    XLINK_NS,
    is_external_href,
    local_name,
    make_relative_href,
    parse_xml_lenient,
    resolve_epub_path,
    serialize_xml_utf8,
)

DEFAULT_COVER_SIZE = "1600x2560"

# Standard e-reader screen aspect ratio (3:4 = 1:1.333, matching Kindle Paperwhite/Scribe,
# Kobo, and iPad/Apple Books reading screens) — distinct from the 1:1.6 bookshelf cover standard.
DEFAULT_ILLUSTRATION_SCREEN_SIZE: tuple[int, int] = (1500, 2000)

COVER_PRESETS: dict[str, tuple[int, int]] = {
    "kindle": (1600, 2560),
    "standard": (1600, 2560),
    "apple": (1600, 2400),
    "kobo": (1600, 2400),
}

_KEEP_KEYWORDS = frozenset({"", "keep", "none", "off", "original", "false"})
_SIZE_RE = re.compile(r"^\s*(\d+)\s*[xX×]\s*(\d+)\s*$")

SUPPORTED_COVER_EXTENSIONS: tuple[str, ...] = (
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".tiff",
    ".tif",
    ".bmp",
    ".gif",
)


def find_sidecar_cover_image(source_path: Path) -> Path | None:
    """Find a sidecar cover image with the same stem next to ``source_path``.

    Supports ``.jpg``, ``.jpeg``, ``.png``, ``.webp``, ``.tiff``, ``.tif``,
    ``.bmp``, and ``.gif`` (case-insensitive).
    """
    parent = source_path.parent
    if not parent.is_dir():
        return None
    stem = source_path.stem

    for ext in SUPPORTED_COVER_EXTENSIONS:
        candidate = parent / f"{stem}{ext}"
        if candidate.is_file():
            return candidate

    stem_lower = stem.lower()
    ext_set = set(SUPPORTED_COVER_EXTENSIONS)
    for entry in sorted(parent.iterdir()):
        if entry.is_file() and entry.stem.lower() == stem_lower and entry.suffix.lower() in ext_set:
            return entry
    return None


def load_external_cover_bytes(
    image_path: Path | str,
    cover_size: str | None = DEFAULT_COVER_SIZE,
    *,
    quality: int = 88,
) -> tuple[bytes, int, int]:
    """Load an external cover image in any Pillow-supported format and encode as JPEG.

    Supports TIFF, PNG, WebP, BMP, GIF, and JPEG. When ``cover_size`` parses to
    ``(W, H)`` (default ``1600x2560``), trims white margins and crops cleanly to
    that aspect ratio; when ``cover_size`` is ``"keep"`` / ``None``, preserves
    original dimensions while encoding to compressed RGB JPEG.

    Raises:
        FileNotFoundError: If ``image_path`` does not exist.
        ValueError: If ``image_path`` cannot be decoded as an image.
    """
    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"Cover image not found: {path}")

    raw_bytes = path.read_bytes()
    parsed = parse_cover_size(cover_size)
    try:
        if parsed is not None:
            return normalize_cover_bytes(raw_bytes, parsed, quality=quality)
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            if opened.mode in {"RGBA", "LA"}:
                bg = Image.new("RGB", opened.size, (255, 255, 255))
                rgba = opened.convert("RGBA")
                bg.paste(rgba, mask=rgba.getchannel("A"))
                rgb = bg
            elif opened.mode != "RGB":
                rgb = opened.convert("RGB")
            else:
                rgb = opened.copy()
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, optimize=True, progressive=False)
        return buf.getvalue(), rgb.size[0], rgb.size[1]
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError(f"Cover file '{path}' is not a valid image: {exc}") from exc


def parse_cover_size(spec: str | None) -> tuple[int, int] | None:
    """Parse a cover size specification into ``(width, height)`` or ``None`` (keep).

    Accepted forms:
    - ``None``, ``"keep"``, ``"none"``, ``"off"``, ``"original"`` -> ``None``
    - Presets: ``"kindle"`` / ``"standard"`` (``1600x2560``), ``"apple"`` / ``"kobo"``
      (``1600x2400``)
    - Explicit dimensions: ``"WxH"`` (e.g. ``"1600x2560"``, ``"1200x1800"``)

    Raises:
        ValueError: If ``spec`` cannot be parsed or dimensions are below 100 px.
    """
    if spec is None:
        return None
    normalized = spec.strip().lower()
    if normalized in _KEEP_KEYWORDS:
        return None
    if normalized in COVER_PRESETS:
        return COVER_PRESETS[normalized]

    match = _SIZE_RE.match(normalized)
    if match is None:
        presets = ", ".join(sorted(COVER_PRESETS))
        raise ValueError(
            f"Invalid cover size {spec!r}. Use 'WxH' (e.g. '1600x2560'), "
            f"a preset ({presets}), or 'keep'."
        )
    width, height = int(match.group(1)), int(match.group(2))
    if width < 100 or height < 100:
        raise ValueError("Cover width and height must each be at least 100 pixels.")
    return (width, height)


def _trim_outer_white_borders(image: Image.Image, *, max_trim_ratio: float = 0.12) -> Image.Image:
    """Trim narrow uniform near-white borders around scanned/PDF cover artwork."""
    rgb = image.convert("RGB") if image.mode != "RGB" else image
    width, height = rgb.size
    if width < 40 or height < 40:
        return rgb

    pixels = rgb.load()
    if pixels is None:
        return rgb

    def _is_white_row(y: int) -> bool:
        step = max(1, width // 64)
        for x in range(0, width, step):
            px = pixels[x, y]
            if isinstance(px, tuple) and (px[0] < 245 or px[1] < 245 or px[2] < 245):
                return False
        return True

    def _is_white_col(x: int) -> bool:
        step = max(1, height // 64)
        for y in range(0, height, step):
            px = pixels[x, y]
            if isinstance(px, tuple) and (px[0] < 245 or px[1] < 245 or px[2] < 245):
                return False
        return True

    max_y_trim = int(height * max_trim_ratio)
    max_x_trim = int(width * max_trim_ratio)

    top = 0
    while top < max_y_trim and _is_white_row(top):
        top += 1
    bottom = height - 1
    while (height - 1 - bottom) < max_y_trim and bottom > top and _is_white_row(bottom):
        bottom -= 1
    left = 0
    while left < max_x_trim and _is_white_col(left):
        left += 1
    right = width - 1
    while (width - 1 - right) < max_x_trim and right > left and _is_white_col(right):
        right -= 1

    if top == 0 and bottom == height - 1 and left == 0 and right == width - 1:
        return rgb
    new_w = right - left + 1
    new_h = bottom - top + 1
    if new_w < width * 0.75 or new_h < height * 0.75:
        return rgb
    return rgb.crop((left, top, right + 1, bottom + 1))


def normalize_cover_bytes(
    raw_bytes: bytes,
    target_size: tuple[int, int],
    *,
    quality: int = 88,
    trim_white_margins: bool = True,
) -> tuple[bytes, int, int]:
    """Crop and size a cover image cleanly to match ``target_size`` aspect ratio.

    Never stretches the artwork and avoids blurry upscaling:
    1. Converts RGBA/palette images cleanly onto white RGB.
    2. Gently trims narrow accidental white borders (up to 12% per edge).
    3. Crops to the exact ``target_height / target_width`` ratio (centered horizontally;
       slightly top-weighted vertically at 40/60 so cover titles stay intact).
    4. Downscales with LANCZOS if larger than ``target_size``.

    Returns:
        ``(jpeg_bytes, final_width, final_height)``.
    """
    target_w, target_h = target_size
    target_ratio = target_h / target_w

    with Image.open(io.BytesIO(raw_bytes)) as opened:
        opened.load()
        if opened.mode in {"RGBA", "LA"}:
            bg = Image.new("RGB", opened.size, (255, 255, 255))
            rgba = opened.convert("RGBA")
            bg.paste(rgba, mask=rgba.getchannel("A"))
            rgb = bg
        elif opened.mode != "RGB":
            rgb = opened.convert("RGB")
        else:
            rgb = opened.copy()

    if trim_white_margins:
        rgb = _trim_outer_white_borders(rgb)

    width, height = rgb.size
    current_ratio = height / max(1, width)

    if abs(current_ratio - target_ratio) > 0.005:
        if current_ratio < target_ratio:
            # Image is wider/shorter than target ratio: center-crop left & right.
            crop_w = max(1, int(round(height / target_ratio)))
            left = max(0, (width - crop_w) // 2)
            rgb = rgb.crop((left, 0, min(width, left + crop_w), height))
        else:
            # Image is taller/narrower than target ratio: crop vertically (40% top / 60% bottom).
            crop_h = max(1, int(round(width * target_ratio)))
            excess = max(0, height - crop_h)
            top = int(round(excess * 0.4))
            rgb = rgb.crop((0, top, width, min(height, top + crop_h)))

    cur_w, cur_h = rgb.size
    if cur_w > target_w or cur_h > target_h:
        rgb = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality, optimize=True, progressive=False)
    return buf.getvalue(), rgb.size[0], rgb.size[1]


def render_cover_xhtml(
    image_href: str,
    width: int,
    height: int,
    *,
    title: str = "Cover",
    language: str = "en",
    epub3: bool = True,
) -> bytes:
    """Render a full-bleed SVG-wrapped ``cover.xhtml`` compatible with Kindle & Apple Books."""
    return render_centered_svg_page_xhtml(
        image_href,
        width,
        height,
        title=title,
        language=language,
        epub3=epub3,
    )


def render_centered_svg_page_xhtml(
    image_href: str,
    width: int,
    height: int,
    *,
    title: str = "Illustration",
    anchor_ids: list[str] | None = None,
    language: str = "en",
    epub3: bool = True,
) -> bytes:
    """Render a full-page XHTML document with horizontally and vertically centered SVG image.

    Works consistently across Apple Books (single & two-page spreads), Kindle, and Kobo
    for both portrait and landscape artwork via ``preserveAspectRatio="xMidYMid meet"``.
    Any ``anchor_ids`` are preserved so existing ``toc.ncx`` / internal links never break.
    """
    preserved = [aid for aid in (anchor_ids or []) if aid]
    body_id_attr = f' id="{escape(preserved[0])}"' if preserved else ""
    extra_anchors = "".join(
        f'    <span id="{escape(aid)}" style="display:none;"></span>\n' for aid in preserved[1:]
    )
    doctype = (
        "<!DOCTYPE html>\n"
        if epub3
        else (
            '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
            '"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n'
        )
    )
    lang_esc = escape(language or "en")
    doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f"{doctype}"
        f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang_esc}">\n'
        "<head>\n"
        f"  <title>{escape(title)}</title>\n"
        '  <style type="text/css">\n'
        "    @page { margin: 0; padding: 0; }\n"
        "    html, body, div {\n"
        "      margin: 0; padding: 0; height: 100%; width: 100%;\n"
        "      box-sizing: border-box; overflow: hidden; text-align: center;\n"
        "    }\n"
        "    svg {\n"
        "      display: block; width: 100%; height: 100%; max-width: 100%; max-height: 100%;\n"
        "    }\n"
        "  </style>\n"
        "</head>\n"
        f"<body{body_id_attr}>\n"
        "  <div>\n"
        f"{extra_anchors}"
        '    <svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'version="1.1" width="100%" height="100%" viewBox="0 0 {width} {height}" '
        'preserveAspectRatio="xMidYMid meet">\n'
        f'      <image width="{width}" height="{height}" xlink:href="{escape(image_href)}"/>\n'
        "    </svg>\n"
        "  </div>\n"
        "</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def rotate_landscape_image(
    image: Image.Image,
    mode: LandscapeRotateMode | str = LandscapeRotateMode.NONE,
    *,
    min_aspect_ratio: float = 1.15,
) -> tuple[Image.Image, bool]:
    """Physically rotate a genuinely landscape image by 90 degrees when ``mode`` requests it.

    Uses lossless Pillow pixel transposition (``ROTATE_90`` for ``ccw``, ``ROTATE_270`` for
    ``cw``) rather than CSS transforms for 100% Kindle/Kobo/Apple Books compatibility.
    Near-square or portrait images (``width < height * min_aspect_ratio``) are never rotated.
    """
    resolved = LandscapeRotateMode(mode)
    if resolved is LandscapeRotateMode.NONE:
        return image, False
    width, height = image.size
    if width < height * min_aspect_ratio:
        return image, False
    if resolved is LandscapeRotateMode.CCW:
        return image.transpose(Image.Transpose.ROTATE_90), True
    return image.transpose(Image.Transpose.ROTATE_270), True


def fit_illustration_bytes(
    raw_bytes: bytes,
    *,
    target_size: tuple[int, int] = DEFAULT_ILLUSTRATION_SCREEN_SIZE,
    max_ratio_tolerance: float = 0.22,
    quality: int = 85,
) -> tuple[bytes, int, int, bool]:
    """Fit a portrait illustration close to the 3:4 screen ratio, leaving wide/other art uncropped.

    If the image is portrait (``height > width``) and its aspect ratio ``h / w`` is within
    ``max_ratio_tolerance`` (default 22%) of ``target_h / target_w`` (default ``3:4`` e-reader
    screen standard ``1500x2000``, distinct from the ``1:1.6`` bookshelf cover ratio), trims
    narrow white borders and crops cleanly to match the reading screen proportion. Landscape or
    significantly different aspect ratios are never cropped.

    Returns:
        ``(jpeg_bytes, width, height, was_fitted)``.
    """
    target_w, target_h = target_size
    target_ratio = target_h / target_w

    with Image.open(io.BytesIO(raw_bytes)) as opened:
        opened.load()
        if opened.mode in {"RGBA", "LA"}:
            bg = Image.new("RGB", opened.size, (255, 255, 255))
            rgba = opened.convert("RGBA")
            bg.paste(rgba, mask=rgba.getchannel("A"))
            rgb = bg
        elif opened.mode != "RGB":
            rgb = opened.convert("RGB")
        else:
            rgb = opened.copy()

    trimmed = _trim_outer_white_borders(rgb)
    w, h = trimmed.size
    current_ratio = h / max(1, w)
    rel_diff = abs(current_ratio - target_ratio) / target_ratio

    if h > w and rel_diff <= max_ratio_tolerance:
        fitted_bytes, fw, fh = normalize_cover_bytes(
            raw_bytes,
            target_size,
            quality=quality,
            trim_white_margins=True,
        )
        return fitted_bytes, fw, fh, True

    buf = io.BytesIO()
    trimmed.save(buf, format="JPEG", quality=quality, optimize=True, progressive=False)
    return buf.getvalue(), w, h, False


def _find_cover_manifest_elem(root: etree._Element) -> etree._Element | None:
    """Locate the OPF manifest ``<item>`` representing the book cover image."""
    meta_cover_id: str | None = None
    manifest_items: list[etree._Element] = []

    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag == "meta" and (elem.get("name") or "").strip().lower() == "cover":
            content = (elem.get("content") or "").strip()
            if content:
                meta_cover_id = content
        elif tag == "item":
            manifest_items.append(elem)

    # Priority 1: EPUB 3 properties="cover-image"
    for item in manifest_items:
        props = (item.get("properties") or "").split()
        if "cover-image" in props:
            return item

    # Priority 2: EPUB 2 <meta name="cover" content="..."/>
    if meta_cover_id:
        for item in manifest_items:
            if (item.get("id") or "").strip() == meta_cover_id:
                mtype = (item.get("media-type") or "").lower()
                if mtype.startswith("image/"):
                    return item

    # Priority 3: Heuristic on manifest id or basename stem == "cover"
    for item in manifest_items:
        mtype = (item.get("media-type") or "").lower()
        if not mtype.startswith("image/"):
            continue
        item_id = (item.get("id") or "").strip().lower()
        href = (item.get("href") or "").strip()
        stem = posixpath.splitext(posixpath.basename(href).lower())[0]
        if item_id in {"cover", "cover-image", "cover_image"} or stem == "cover":
            return item

    return None


def _is_epub3_package(root: etree._Element) -> bool:
    """Return ``True`` when the OPF ``<package>`` declares EPUB 3.x."""
    return (root.get("version") or "").strip().startswith("3")


def _ensure_cover_opf_declarations(root: etree._Element, cover_item: etree._Element) -> bool:
    """Ensure schema-valid cover declarations for EPUB 2 (meta) and EPUB 3 (meta + property)."""
    changed = False
    cover_id = (cover_item.get("id") or "").strip()

    # 1. Only add EPUB 3 `properties="cover-image"` when the package is EPUB 3.x
    # (OPF 2.0 schema forbids the `properties` attribute on `<item>`).
    if _is_epub3_package(root):
        props = (cover_item.get("properties") or "").split()
        if "cover-image" not in props:
            props.append("cover-image")
            cover_item.set("properties", " ".join(props))
            changed = True

    # 2. Ensure <meta name="cover" content="<cover_id>"/> inside <metadata>
    if cover_id:
        metadata_elem: etree._Element | None = None
        existing_meta: etree._Element | None = None
        for elem in root.iter():
            tag = local_name(elem.tag)
            if tag == "metadata" and metadata_elem is None:
                metadata_elem = elem
            elif tag == "meta" and (elem.get("name") or "").strip().lower() == "cover":
                existing_meta = elem

        if existing_meta is not None:
            if existing_meta.get("content") != cover_id:
                existing_meta.set("content", cover_id)
                changed = True
        elif metadata_elem is not None:
            ns = (
                metadata_elem.tag.split("}", 1)[0][1:]
                if isinstance(metadata_elem.tag, str) and metadata_elem.tag.startswith("{")
                else OPF_NS
            )
            meta_el = etree.SubElement(metadata_elem, f"{{{ns}}}meta")
            meta_el.set("name", "cover")
            meta_el.set("content", cover_id)
            changed = True

    return changed


def _update_cover_references_in_xhtml(
    files: dict[str, bytes],
    old_path: str,
    new_path: str,
    new_width: int,
    new_height: int,
) -> None:
    """Update cover image references and SVG viewBox dimensions across XHTML documents."""
    xlink_href_attr = f"{{{XLINK_NS}}}href"

    for member in list(files.keys()):
        if not member.lower().endswith((".xhtml", ".html", ".htm")):
            continue
        root = parse_xml_lenient(files[member])
        if root is None:
            continue

        changed = False
        for elem in root.iter():
            tag = local_name(elem.tag)
            if tag == "img":
                src = (elem.get("src") or "").strip()
                if src and not is_external_href(src):
                    resolved, frag = resolve_epub_path(member, src)
                    if resolved == old_path and old_path != new_path:
                        elem.set("src", make_relative_href(member, new_path, frag))
                        changed = True
            elif tag == "image":
                for attr in (xlink_href_attr, "href"):
                    href = (elem.get(attr) or "").strip()
                    if not href or is_external_href(href):
                        continue
                    resolved, frag = resolve_epub_path(member, href)
                    if resolved == old_path:
                        if old_path != new_path:
                            elem.set(attr, make_relative_href(member, new_path, frag))
                            changed = True
                        if elem.get("width") and elem.get("height"):
                            elem.set("width", str(new_width))
                            elem.set("height", str(new_height))
                            changed = True
                        parent = elem.getparent()
                        if (
                            parent is not None
                            and local_name(parent.tag) == "svg"
                            and parent.get("viewBox")
                        ):
                            parent.set("viewBox", f"0 0 {new_width} {new_height}")
                            changed = True

        if changed:
            files[member] = serialize_xml_utf8(root)


def find_cover_member_path(
    opf_path: str | None,
    files: dict[str, bytes],
) -> str | None:
    """Return the ZIP member path of the cover image if one is declared in ``content.opf``."""
    if not opf_path or opf_path not in files:
        return None
    root = parse_xml_lenient(files[opf_path])
    if root is None:
        return None
    cover_item = _find_cover_manifest_elem(root)
    if cover_item is None:
        return None
    href = (cover_item.get("href") or "").strip()
    if not href:
        return None
    full_path, _ = resolve_epub_path(opf_path, href)
    return full_path if full_path in files else None


def normalize_epub_cover(
    archive: EpubArchive,
    opf_path: str | None,
    *,
    cover_size: str | None = DEFAULT_COVER_SIZE,
    quality: int = 88,
) -> tuple[bool, str | None, tuple[int, int] | None]:
    """Normalize the cover image inside ``archive`` and sync OPF cover metadata.

    Always ensures both EPUB 2 (``<meta name="cover">``) and EPUB 3
    (``properties="cover-image"``) declarations are present when a cover exists.
    When ``cover_size`` parses to ``(W, H)``, crops/resizes the cover cleanly
    to that standard aspect ratio and updates any SVG cover page viewBox.

    Returns:
        ``(modified, cover_path, final_dimensions)``.
    """
    if not opf_path or opf_path not in archive.files:
        return False, None, None

    root = parse_xml_lenient(archive.files[opf_path])
    if root is None:
        return False, None, None

    cover_item = _find_cover_manifest_elem(root)
    if cover_item is None:
        return False, None, None

    opf_changed = _ensure_cover_opf_declarations(root, cover_item)
    href = (cover_item.get("href") or "").strip()
    if not href:
        if opf_changed:
            archive.files[opf_path] = serialize_xml_utf8(root)
        return opf_changed, None, None

    old_path, _ = resolve_epub_path(opf_path, href)
    if old_path not in archive.files:
        if opf_changed:
            archive.files[opf_path] = serialize_xml_utf8(root)
        return opf_changed, None, None

    parsed_size = parse_cover_size(cover_size)
    if parsed_size is None:
        if opf_changed:
            archive.files[opf_path] = serialize_xml_utf8(root)
        return opf_changed, old_path, None

    try:
        new_bytes, new_w, new_h = normalize_cover_bytes(
            archive.files[old_path],
            parsed_size,
            quality=quality,
        )
    except (UnidentifiedImageError, OSError):
        if opf_changed:
            archive.files[opf_path] = serialize_xml_utf8(root)
        return opf_changed, old_path, None

    ext = posixpath.splitext(old_path.lower())[1]
    new_path = old_path
    if ext not in {".jpg", ".jpeg"}:
        stem, _ = posixpath.splitext(old_path)
        candidate = f"{stem}.jpg"
        counter = 1
        while candidate in archive.files and candidate != old_path:
            candidate = f"{stem}_{counter}.jpg"
            counter += 1
        new_path = candidate
        del archive.files[old_path]
        cover_item.set("href", make_relative_href(opf_path, new_path))
        cover_item.set("media-type", "image/jpeg")
        opf_changed = True
    elif (cover_item.get("media-type") or "").lower() != "image/jpeg":
        cover_item.set("media-type", "image/jpeg")
        opf_changed = True

    archive.files[new_path] = new_bytes
    _update_cover_references_in_xhtml(archive.files, old_path, new_path, new_w, new_h)

    if opf_changed:
        archive.files[opf_path] = serialize_xml_utf8(root)

    return True, new_path, (new_w, new_h)


def set_epub_cover_from_file(
    archive: EpubArchive,
    opf_path: str | None,
    cover_image_path: Path | str,
    *,
    cover_size: str | None = DEFAULT_COVER_SIZE,
    quality: int = 88,
) -> tuple[bool, str | None, tuple[int, int] | None]:
    """Replace or inject an EPUB cover from an external image file (TIFF/PNG/WebP/JPG/etc.)."""
    if not opf_path or opf_path not in archive.files:
        return False, None, None

    root = parse_xml_lenient(archive.files[opf_path])
    if root is None:
        return False, None, None

    jpg_bytes, new_w, new_h = load_external_cover_bytes(
        cover_image_path,
        cover_size=cover_size,
        quality=quality,
    )

    cover_item = _find_cover_manifest_elem(root)
    if cover_item is not None:
        old_href = (cover_item.get("href") or "").strip()
        old_path, _ = resolve_epub_path(opf_path, old_href) if old_href else ("", None)
        ext = posixpath.splitext(old_path.lower())[1]
        if old_path and ext in {".jpg", ".jpeg"}:
            new_path = old_path
        elif old_path:
            stem, _ = posixpath.splitext(old_path)
            new_path = f"{stem}.jpg"
            counter = 1
            while new_path in archive.files and new_path != old_path:
                new_path = f"{stem}_{counter}.jpg"
                counter += 1
            archive.files.pop(old_path, None)
        else:
            opf_dir = posixpath.dirname(opf_path)
            new_path = (
                posixpath.join(opf_dir, "images/cover.jpg") if opf_dir else "images/cover.jpg"
            )

        archive.files[new_path] = jpg_bytes
        cover_item.set("href", make_relative_href(opf_path, new_path))
        cover_item.set("media-type", "image/jpeg")
        _ensure_cover_opf_declarations(root, cover_item)
        if old_path:
            _update_cover_references_in_xhtml(archive.files, old_path, new_path, new_w, new_h)
        archive.files[opf_path] = serialize_xml_utf8(root)
        return True, new_path, (new_w, new_h)

    is_epub3 = _is_epub3_package(root)
    opf_dir = posixpath.dirname(opf_path)
    cover_img_path = posixpath.join(opf_dir, "images/cover.jpg") if opf_dir else "images/cover.jpg"
    cover_xhtml_path = posixpath.join(opf_dir, "cover.xhtml") if opf_dir else "cover.xhtml"
    archive.files[cover_img_path] = jpg_bytes
    archive.files[cover_xhtml_path] = render_cover_xhtml(
        make_relative_href(cover_xhtml_path, cover_img_path),
        new_w,
        new_h,
        epub3=is_epub3,
    )

    manifest_elem = next((el for el in root.iter() if local_name(el.tag) == "manifest"), None)
    spine_elem = next((el for el in root.iter() if local_name(el.tag) == "spine"), None)
    if manifest_elem is not None:
        ns = (
            manifest_elem.tag.split("}", 1)[0][1:]
            if isinstance(manifest_elem.tag, str) and manifest_elem.tag.startswith("{")
            else OPF_NS
        )
        cov_img_item = etree.SubElement(manifest_elem, f"{{{ns}}}item")
        cov_img_item.set("id", "cover-image")
        cov_img_item.set("href", make_relative_href(opf_path, cover_img_path))
        cov_img_item.set("media-type", "image/jpeg")
        if is_epub3:
            cov_img_item.set("properties", "cover-image")
        _ensure_cover_opf_declarations(root, cov_img_item)

        cov_page_item = etree.SubElement(manifest_elem, f"{{{ns}}}item")
        cov_page_item.set("id", "cover-page")
        cov_page_item.set("href", make_relative_href(opf_path, cover_xhtml_path))
        cov_page_item.set("media-type", "application/xhtml+xml")
        if is_epub3:
            cov_page_item.set("properties", "svg")

        if spine_elem is not None:
            itemref = etree.Element(f"{{{ns}}}itemref")
            itemref.set("idref", "cover-page")
            spine_elem.insert(0, itemref)

    archive.files[opf_path] = serialize_xml_utf8(root)
    return True, cover_img_path, (new_w, new_h)


_ILLUSTRATION_WRAPPER_STYLE = (
    "margin: 0; padding: 0; text-align: center; "
    "page-break-before: always; page-break-after: always; "
    "display: flex; align-items: center; justify-content: center; min-height: 96vh;"
)
_ILLUSTRATION_IMG_STYLE = (
    "max-width: 100%; max-height: 96vh; width: auto; height: auto; display: block; margin: 0 auto;"
)


def _inspect_and_fit_illustration(
    archive: EpubArchive,
    img_path: str,
    *,
    target_size: tuple[int, int],
    fit_portrait: bool,
    rotate_landscape: LandscapeRotateMode,
    quality: int,
    checked_images: set[str],
    large_image_dims: dict[str, tuple[int, int]],
    fitted_images: set[str],
    rotated_images: set[str],
    min_side: int = 350,
    min_pixels: int = 200_000,
) -> tuple[int, int] | None:
    """Return ``(w, h)`` if ``img_path`` is a large illustration, rotating/fitting if enabled."""
    if img_path in checked_images:
        return large_image_dims.get(img_path)

    checked_images.add(img_path)
    try:
        with Image.open(io.BytesIO(archive.files[img_path])) as opened:
            opened.load()
            w, h = opened.size
            is_transparent_png = False
            if opened.mode in {"RGBA", "LA"}:
                extrema = opened.getchannel("A").getextrema()
                is_transparent_png = (
                    isinstance(extrema, tuple)
                    and len(extrema) == 2
                    and isinstance(extrema[0], int | float)
                    and extrema[0] < 255
                )
            elif opened.mode == "P" and "transparency" in opened.info:
                extrema = opened.convert("RGBA").getchannel("A").getextrema()
                is_transparent_png = (
                    isinstance(extrema, tuple)
                    and len(extrema) == 2
                    and isinstance(extrema[0], int | float)
                    and extrema[0] < 255
                )

            if min(w, h) < min_side or (w * h) < min_pixels:
                return None

            working_bytes = archive.files[img_path]
            rotated_img, was_rotated = rotate_landscape_image(opened, rotate_landscape)
            if was_rotated:
                w, h = rotated_img.size
                buf = io.BytesIO()
                if is_transparent_png or posixpath.splitext(img_path.lower())[1] == ".png":
                    rotated_img.save(buf, format="PNG", optimize=True)
                else:
                    rgb = rotated_img.convert("RGB") if rotated_img.mode != "RGB" else rotated_img
                    rgb.save(buf, format="JPEG", quality=quality, optimize=True, progressive=False)
                working_bytes = buf.getvalue()
                archive.files[img_path] = working_bytes
                rotated_images.add(img_path)

        if fit_portrait and not is_transparent_png:
            fitted_bytes, fw, fh, was_fitted = fit_illustration_bytes(
                working_bytes,
                target_size=target_size,
                quality=quality,
            )
            if was_fitted:
                archive.files[img_path] = fitted_bytes
                fitted_images.add(img_path)
                w, h = fw, fh
        large_image_dims[img_path] = (w, h)
        return (w, h)
    except (UnidentifiedImageError, OSError):
        return None


def normalize_epub_illustrations(
    archive: EpubArchive,
    opf_path: str | None,
    *,
    cover_size: str | None = None,
    fit_portrait: bool = False,
    rotate_landscape: LandscapeRotateMode | str = LandscapeRotateMode.NONE,
    quality: int = 85,
) -> tuple[int, int]:
    """Center standalone full-page illustrations in an existing EPUB; optionally rotate/fit art.

    - Dedicated single-illustration XHTML pages (body has 1 large ``<img>`` and no prose)
      are upgraded to a full-page centered SVG wrapper (``preserveAspectRatio="xMidYMid meet"``)
      preserving all element ``id`` anchors, guaranteeing identical vertical + horizontal
      centering in Apple Books (single & two-page spreads) and Kindle.
    - Existing single-SVG illustration pages also have their image rotated/fitted and their
      ``viewBox`` + ``<image>`` dimensions updated when ``rotate_landscape`` or ``fit_portrait``
      is enabled (never touching the book cover).
    - Standalone ``<p>``/``<div>`` image blocks inside multi-paragraph chapters receive clean
      centered flex styling with zero converter top-margin drift.
    - By default (``fit_portrait=False``, ``rotate_landscape='none'``), original illustration
      aspect ratios and orientations are preserved uncropped.

    Returns:
        ``(centered_or_updated_count, fitted_or_rotated_image_count)``.
    """
    _ = cover_size  # Kept for signature compatibility; interior screens use 3:4 standard.
    target_size = DEFAULT_ILLUSTRATION_SCREEN_SIZE
    resolved_rotate = LandscapeRotateMode(rotate_landscape)
    cover_member = find_cover_member_path(opf_path, archive.files)
    opf_root = (
        parse_xml_lenient(archive.files[opf_path])
        if opf_path and opf_path in archive.files
        else None
    )
    is_epub3 = opf_root is not None and _is_epub3_package(opf_root)
    svg_upgraded_members: set[str] = set()

    centered_count = 0
    fitted_images: set[str] = set()
    rotated_images: set[str] = set()
    checked_images: set[str] = set()
    large_image_dims: dict[str, tuple[int, int]] = {}
    xlink_href_attr = f"{{{XLINK_NS}}}href"

    for member in list(archive.files.keys()):
        if not member.lower().endswith((".xhtml", ".html", ".htm")):
            continue
        root = parse_xml_lenient(archive.files[member])
        if root is None:
            continue

        body = next((el for el in root.iter() if local_name(el.tag) == "body"), None)
        if body is None:
            continue

        # Fast path 1: dedicated single-image XHTML page (no prose in <body>, exactly 1 <img>).
        body_imgs = [el for el in body.iter() if local_name(el.tag) == "img"]
        body_svgs = [el for el in body.iter() if local_name(el.tag) == "svg"]
        body_text = "".join(t for t in body.itertext() if isinstance(t, str)).strip()
        if len(body_imgs) == 1 and not body_svgs and not body_text:
            raw_src = (body_imgs[0].get("src") or "").strip()
            if raw_src and not is_external_href(raw_src):
                img_path, _ = resolve_epub_path(member, raw_src)
                if (
                    img_path in archive.files
                    and img_path != cover_member
                    and posixpath.splitext(img_path.lower())[1] in {".jpg", ".jpeg", ".png"}
                ):
                    dims = _inspect_and_fit_illustration(
                        archive,
                        img_path,
                        target_size=target_size,
                        fit_portrait=fit_portrait,
                        rotate_landscape=resolved_rotate,
                        quality=quality,
                        checked_images=checked_images,
                        large_image_dims=large_image_dims,
                        fitted_images=fitted_images,
                        rotated_images=rotated_images,
                        min_side=150,
                        min_pixels=40_000,
                    )
                    if dims is not None:
                        title_el = next(
                            (el for el in root.iter() if local_name(el.tag) == "title"), None
                        )
                        page_title = (
                            title_el.text.strip()
                            if title_el is not None and title_el.text
                            else "Illustration"
                        )
                        anchor_ids: list[str] = []
                        for el in body.iter():
                            eid = el.get("id")
                            if eid and eid not in anchor_ids:
                                anchor_ids.append(eid)
                        archive.files[member] = render_centered_svg_page_xhtml(
                            make_relative_href(member, img_path),
                            dims[0],
                            dims[1],
                            title=page_title,
                            anchor_ids=anchor_ids,
                            epub3=is_epub3,
                        )
                        svg_upgraded_members.add(member)
                        centered_count += 1
                        continue

        # Fast path 1b: existing single-SVG illustration page when rotate/fit is requested.
        if (
            (resolved_rotate is not LandscapeRotateMode.NONE or fit_portrait)
            and len(body_svgs) == 1
            and not body_imgs
            and not body_text
        ):
            svg_el = body_svgs[0]
            svg_images = [el for el in svg_el.iter() if local_name(el.tag) == "image"]
            if len(svg_images) == 1:
                svg_img = svg_images[0]
                raw_href = (svg_img.get(xlink_href_attr) or svg_img.get("href") or "").strip()
                if raw_href and not is_external_href(raw_href):
                    img_path, _ = resolve_epub_path(member, raw_href)
                    if (
                        img_path in archive.files
                        and img_path != cover_member
                        and posixpath.splitext(img_path.lower())[1] in {".jpg", ".jpeg", ".png"}
                    ):
                        dims = _inspect_and_fit_illustration(
                            archive,
                            img_path,
                            target_size=target_size,
                            fit_portrait=fit_portrait,
                            rotate_landscape=resolved_rotate,
                            quality=quality,
                            checked_images=checked_images,
                            large_image_dims=large_image_dims,
                            fitted_images=fitted_images,
                            rotated_images=rotated_images,
                            min_side=150,
                            min_pixels=40_000,
                        )
                        if dims is not None and (
                            img_path in rotated_images or img_path in fitted_images
                        ):
                            svg_el.set("viewBox", f"0 0 {dims[0]} {dims[1]}")
                            svg_img.set("width", str(dims[0]))
                            svg_img.set("height", str(dims[1]))
                            archive.files[member] = serialize_xml_utf8(root)
                            centered_count += 1
                            continue

        # Path 2: standalone image blocks inside a multi-paragraph chapter XHTML.
        doc_changed = False
        for elem in body.iter():
            tag = local_name(elem.tag)
            if tag not in {"p", "div", "figure"}:
                continue
            if tag == "figure" and "inline-figure" in (elem.get("class") or "").split():
                # Keep inline figures & rasterized tables unrotated and uncropped in reading flow.
                continue
            children = list(elem)
            if len(children) != 1 or local_name(children[0].tag) != "img":
                continue
            if (elem.text and elem.text.strip()) or (children[0].tail and children[0].tail.strip()):
                continue

            img_elem = children[0]
            raw_src = (img_elem.get("src") or "").strip()
            if not raw_src or is_external_href(raw_src):
                continue
            img_path, _ = resolve_epub_path(member, raw_src)
            if img_path not in archive.files or img_path == cover_member:
                continue
            if posixpath.splitext(img_path.lower())[1] not in {".jpg", ".jpeg", ".png"}:
                continue

            dims = _inspect_and_fit_illustration(
                archive,
                img_path,
                target_size=target_size,
                fit_portrait=fit_portrait,
                rotate_landscape=resolved_rotate,
                quality=quality,
                checked_images=checked_images,
                large_image_dims=large_image_dims,
                fitted_images=fitted_images,
                rotated_images=rotated_images,
            )
            if dims is not None:
                elem.set("style", _ILLUSTRATION_WRAPPER_STYLE)
                img_elem.set("style", _ILLUSTRATION_IMG_STYLE)
                centered_count += 1
                doc_changed = True

        if doc_changed:
            archive.files[member] = serialize_xml_utf8(root)

    # In EPUB 3.0, any manifest item upgraded to inline <svg> MUST declare properties="svg".
    if is_epub3 and opf_root is not None and opf_path and svg_upgraded_members:
        opf_updated = False
        for item_el in opf_root.iter():
            if local_name(item_el.tag) != "item":
                continue
            href = (item_el.get("href") or "").strip()
            if not href:
                continue
            resolved_item, _ = resolve_epub_path(opf_path, href)
            if resolved_item in svg_upgraded_members:
                props = (item_el.get("properties") or "").split()
                if "svg" not in props:
                    props.append("svg")
                    item_el.set("properties", " ".join(props))
                    opf_updated = True
        if opf_updated:
            archive.files[opf_path] = serialize_xml_utf8(opf_root)

    return centered_count, len(fitted_images | rotated_images)
