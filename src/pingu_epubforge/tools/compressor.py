"""Smart PNG-to-JPEG image optimizer and target-size EPUB compressor."""

from __future__ import annotations

import io
import posixpath
import re
from pathlib import Path

from lxml import etree
from PIL import Image, UnidentifiedImageError

from pingu_epubforge.core.cover_utils import (
    DEFAULT_COVER_SIZE,
    find_cover_member_path,
    normalize_epub_cover,
    parse_cover_size,
)
from pingu_epubforge.core.epub_io import EpubArchive, is_os_junk, resolve_output_path
from pingu_epubforge.core.models import CompressedImageResult, CompressionReport
from pingu_epubforge.core.xml_utils import (
    XLINK_NS,
    extract_opf_path,
    is_external_href,
    local_name,
    make_relative_href,
    parse_xml_lenient,
    resolve_epub_path,
)
from pingu_epubforge.tools.auditor import audit_epub

_CSS_URL_RE = re.compile(r"""url\(\s*(['"]?)([^'")]+)\1\s*\)""", re.IGNORECASE)
_ADAPTIVE_DIMENSIONS = (2048, 1600, 1280, 1024, 800)


def _serialize_xml_utf8(root: etree._Element) -> bytes:
    """Serialize an lxml element with a canonical UTF-8 XML declaration."""
    body = etree.tostring(root, encoding="utf-8", xml_declaration=False)
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + body + b"\n"


def _has_real_transparency(image: Image.Image) -> bool:
    """Return ``True`` if an image actually contains non-opaque pixels."""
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


def _collision_safe_jpg_path(png_path: str, taken: set[str]) -> str:
    """Choose a collision-safe ``.jpg`` path replacing a ``.png`` path."""
    stem, _ = posixpath.splitext(png_path)
    candidate = f"{stem}.jpg"
    if candidate not in taken:
        return candidate
    counter = 1
    while True:
        alt = f"{stem}_{counter}.jpg"
        if alt not in taken:
            return alt
        counter += 1


def _resize_if_needed(
    image: Image.Image,
    max_width: int | None,
    max_height: int | None,
) -> tuple[Image.Image, bool]:
    """Downscale ``image`` proportionally if it exceeds ``max_width`` or ``max_height``."""
    width, height = image.size
    scale = 1.0
    if max_width is not None and width > max_width:
        scale = min(scale, max_width / width)
    if max_height is not None and height > max_height:
        scale = min(scale, max_height / height)

    if scale >= 1.0:
        return image, False

    new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return image.resize(new_size, Image.Resampling.LANCZOS), True


def _encode_jpeg(image: Image.Image, quality: int) -> bytes:
    """Encode a Pillow image as baseline RGB JPEG for maximum e-reader compatibility."""
    if image.mode in {"RGBA", "LA"}:
        background = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.getchannel("A"))
        rgb = background
    elif image.mode != "RGB":
        rgb = image.convert("RGB")
    else:
        rgb = image

    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality, optimize=True, progressive=False)
    return buf.getvalue()


def _encode_png(image: Image.Image) -> bytes:
    """Encode a Pillow image as an optimized PNG."""
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _rewrite_css_image_urls(
    css_path: str,
    css_bytes: bytes,
    rename_map: dict[str, str],
) -> bytes:
    """Update CSS ``url(...)`` references after PNG-to-JPEG renames."""
    try:
        css_text = css_bytes.decode("utf-8")
    except UnicodeDecodeError:
        css_text = css_bytes.decode("latin-1")

    changed = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal changed
        quote_char = match.group(1)
        raw_url = match.group(2).strip()
        if not raw_url or is_external_href(raw_url):
            return match.group(0)
        target_path, fragment = resolve_epub_path(css_path, raw_url)
        new_target = rename_map.get(target_path)
        if new_target is None:
            return match.group(0)
        changed = True
        new_href = make_relative_href(css_path, new_target, fragment)
        return f"url({quote_char}{new_href}{quote_char})"

    updated = _CSS_URL_RE.sub(_replace, css_text)
    return updated.encode("utf-8") if changed else css_bytes


def _synchronize_references(
    files: dict[str, bytes],
    opf_path: str | None,
    rename_map: dict[str, str],
) -> None:
    """Synchronize OPF manifest, XHTML/SVG image tags, and CSS URLs after renames."""
    if not rename_map:
        return

    xlink_href_attr = f"{{{XLINK_NS}}}href"

    for member in list(files.keys()):
        lower = member.lower()
        payload = files[member]

        if member == opf_path or lower.endswith(".opf"):
            root = parse_xml_lenient(payload)
            if root is None:
                continue
            changed = False
            for elem in root.iter():
                if local_name(elem.tag) != "item":
                    continue
                raw_href = elem.get("href", "").strip()
                if not raw_href or is_external_href(raw_href):
                    continue
                target_path, _ = resolve_epub_path(member, raw_href)
                new_target = rename_map.get(target_path)
                if new_target is None:
                    continue
                elem.set("href", make_relative_href(member, new_target))
                elem.set("media-type", "image/jpeg")
                changed = True
            if changed:
                files[member] = _serialize_xml_utf8(root)

        elif lower.endswith((".xhtml", ".html", ".htm", ".svg")):
            root = parse_xml_lenient(payload)
            if root is None:
                continue
            changed = False
            for elem in root.iter():
                tag = local_name(elem.tag)
                attrs: tuple[str, ...] = ()
                if tag == "img":
                    attrs = ("src",)
                elif tag == "image":
                    attrs = (xlink_href_attr, "href")
                elif tag == "a":
                    attrs = ("href",)
                for attr in attrs:
                    raw_val = elem.get(attr, "").strip()
                    if not raw_val or is_external_href(raw_val):
                        continue
                    target_path, fragment = resolve_epub_path(member, raw_val)
                    new_target = rename_map.get(target_path)
                    if new_target is None:
                        continue
                    elem.set(attr, make_relative_href(member, new_target, fragment))
                    changed = True
            if changed:
                files[member] = _serialize_xml_utf8(root)

        elif lower.endswith(".css"):
            files[member] = _rewrite_css_image_urls(member, payload, rename_map)


def _optimize_pass(
    source_archive: EpubArchive,
    opf_path: str | None,
    *,
    quality: int,
    max_width: int | None,
    max_height: int | None,
    keep_transparent_png: bool,
    cover_member: str | None = None,
    cover_size: str | None = DEFAULT_COVER_SIZE,
) -> tuple[EpubArchive, list[CompressedImageResult], int, int, int]:
    """Run a single non-destructive optimization pass from original source bytes."""
    new_files: dict[str, bytes] = {}
    for member, payload in source_archive.files.items():
        if not is_os_junk(member):
            new_files[member] = payload

    taken_paths: set[str] = set(new_files.keys())
    rename_map: dict[str, str] = {}
    results: list[CompressedImageResult] = []
    converted_count = 0
    recompressed_count = 0
    skipped_count = 0

    for member in list(new_files.keys()):
        if cover_member is not None and member == cover_member:
            continue
        ext = posixpath.splitext(member.lower())[1]
        if ext not in {".png", ".jpg", ".jpeg"}:
            continue

        raw_bytes = new_files[member]
        orig_len = len(raw_bytes)

        try:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                opened.load()
                img_format = (opened.format or "").upper()
                has_alpha = _has_real_transparency(opened)
                working_img, resized = _resize_if_needed(opened, max_width, max_height)

                if img_format == "PNG" or ext == ".png":
                    if has_alpha and keep_transparent_png:
                        opt_png = _encode_png(working_img)
                        if resized or len(opt_png) < orig_len:
                            new_files[member] = opt_png
                            recompressed_count += 1
                            results.append(
                                CompressedImageResult(
                                    original_path=member,
                                    new_path=member,
                                    original_bytes=orig_len,
                                    new_bytes=len(opt_png),
                                    converted_to_jpeg=False,
                                    resized=resized,
                                )
                            )
                        else:
                            skipped_count += 1
                            results.append(
                                CompressedImageResult(
                                    original_path=member,
                                    new_path=member,
                                    original_bytes=orig_len,
                                    new_bytes=orig_len,
                                    converted_to_jpeg=False,
                                    resized=False,
                                    skipped_reason="transparent_png_kept",
                                )
                            )
                        continue

                    jpg_bytes = _encode_jpeg(working_img, quality=quality)
                    if resized or len(jpg_bytes) < orig_len:
                        new_path = _collision_safe_jpg_path(member, taken_paths)
                        taken_paths.add(new_path)
                        rename_map[member] = new_path
                        del new_files[member]
                        new_files[new_path] = jpg_bytes
                        converted_count += 1
                        results.append(
                            CompressedImageResult(
                                original_path=member,
                                new_path=new_path,
                                original_bytes=orig_len,
                                new_bytes=len(jpg_bytes),
                                converted_to_jpeg=True,
                                resized=resized,
                            )
                        )
                    else:
                        skipped_count += 1
                        results.append(
                            CompressedImageResult(
                                original_path=member,
                                new_path=member,
                                original_bytes=orig_len,
                                new_bytes=orig_len,
                                converted_to_jpeg=False,
                                resized=False,
                                skipped_reason="png_already_smaller",
                            )
                        )

                elif img_format in {"JPEG", "JPG"} or ext in {".jpg", ".jpeg"}:
                    jpg_bytes = _encode_jpeg(working_img, quality=quality)
                    if resized or len(jpg_bytes) < orig_len:
                        new_files[member] = jpg_bytes
                        recompressed_count += 1
                        results.append(
                            CompressedImageResult(
                                original_path=member,
                                new_path=member,
                                original_bytes=orig_len,
                                new_bytes=len(jpg_bytes),
                                converted_to_jpeg=False,
                                resized=resized,
                            )
                        )
                    else:
                        skipped_count += 1
                        results.append(
                            CompressedImageResult(
                                original_path=member,
                                new_path=member,
                                original_bytes=orig_len,
                                new_bytes=orig_len,
                                converted_to_jpeg=False,
                                resized=False,
                                skipped_reason="jpeg_already_optimal",
                            )
                        )
        except (UnidentifiedImageError, OSError):
            skipped_count += 1
            results.append(
                CompressedImageResult(
                    original_path=member,
                    new_path=member,
                    original_bytes=orig_len,
                    new_bytes=orig_len,
                    converted_to_jpeg=False,
                    resized=False,
                    skipped_reason="unreadable_image",
                )
            )

    _synchronize_references(new_files, opf_path, rename_map)

    candidate_archive = EpubArchive(
        source_path=source_archive.source_path,
        files=new_files,
        entries_meta=[],
        archive_size_bytes=source_archive.archive_size_bytes,
    )

    if cover_member is not None and cover_member in candidate_archive.files:
        orig_cov_len = len(candidate_archive.files[cover_member])
        cov_modified, new_cov_path, _ = normalize_epub_cover(
            candidate_archive,
            opf_path,
            cover_size=cover_size,
            quality=max(quality, 75),
        )
        if cov_modified and new_cov_path is not None and new_cov_path in candidate_archive.files:
            new_cov_len = len(candidate_archive.files[new_cov_path])
            was_png = posixpath.splitext(cover_member.lower())[1] == ".png"
            converted_cov = was_png and new_cov_path != cover_member
            if converted_cov:
                converted_count += 1
            else:
                recompressed_count += 1
            results.append(
                CompressedImageResult(
                    original_path=cover_member,
                    new_path=new_cov_path,
                    original_bytes=orig_cov_len,
                    new_bytes=new_cov_len,
                    converted_to_jpeg=converted_cov,
                    resized=True,
                )
            )
        else:
            skipped_count += 1
            results.append(
                CompressedImageResult(
                    original_path=cover_member,
                    new_path=cover_member,
                    original_bytes=orig_cov_len,
                    new_bytes=orig_cov_len,
                    converted_to_jpeg=False,
                    resized=False,
                    skipped_reason="cover_kept",
                )
            )

    return candidate_archive, results, converted_count, recompressed_count, skipped_count


def _build_quality_schedule(initial_quality: int, min_quality: int) -> list[int]:
    """Generate a descending JPEG quality schedule from ``initial_quality`` to ``min_quality``."""
    floor = max(1, min(min_quality, initial_quality))
    levels: list[int] = []
    current = initial_quality
    while current > floor:
        levels.append(current)
        current -= 5
    if not levels or levels[-1] != floor:
        levels.append(floor)
    return levels


def compress_epub(
    input_path: Path | str,
    output_path: Path | str | None = None,
    *,
    in_place: bool = False,
    quality: int = 82,
    max_width: int | None = None,
    max_height: int | None = None,
    max_mb: float | None = None,
    min_quality: int = 65,
    keep_transparent_png: bool = True,
    cover_size: str | None = DEFAULT_COVER_SIZE,
) -> CompressionReport:
    """Optimize images inside an EPUB and optionally target a maximum file size.

    Converts opaque PNGs to JPEG with collision-safe filenames, keeps truly
    transparent PNGs intact by default, updates all OPF/XHTML/CSS references,
    and optionally iterates JPEG quality and max resolution down until the
    packaged EPUB meets ``max_mb``.

    Args:
        input_path: Source ``.epub`` file.
        output_path: Optional destination path (defaults to ``<stem>.compressed.epub``).
        in_place: When ``True``, atomically overwrites ``input_path``.
        quality: Initial JPEG quality (1-95, default ``82``).
        max_width: Optional maximum image width in pixels.
        max_height: Optional maximum image height in pixels.
        max_mb: Optional target maximum EPUB size in megabytes (e.g. ``45.0``).
        min_quality: Lowest JPEG quality allowed during adaptive target-size mode.
        keep_transparent_png: Preserve PNG format when the alpha channel has real
            transparent pixels.

    Returns:
        A :class:`CompressionReport` with size savings, per-image details, and
        a post-compression :class:`AuditReport`.
    """
    if not (1 <= quality <= 95):
        raise ValueError("quality must be between 1 and 95.")
    if not (1 <= min_quality <= 95):
        raise ValueError("min_quality must be between 1 and 95.")
    if max_mb is not None and max_mb <= 0:
        raise ValueError("max_mb must be greater than 0.")
    parse_cover_size(cover_size)

    src = Path(input_path)
    dest = resolve_output_path(
        src,
        Path(output_path) if output_path is not None else None,
        in_place=in_place,
        suffix="compressed",
    )

    source_archive = EpubArchive.from_path(src)
    container_bytes = source_archive.files.get("META-INF/container.xml")
    opf_path: str | None = None
    if container_bytes is not None:
        try:
            opf_path = extract_opf_path(container_bytes)
        except etree.XMLSyntaxError:
            opf_path = None
    cover_member = find_cover_member_path(opf_path, source_archive.files)

    target_bytes = int(max_mb * 1024 * 1024) if max_mb is not None else None

    # Build candidate (quality, max_w, max_h) attempts; always re-encode from original
    # source bytes to prevent multi-generation JPEG loss.
    attempts: list[tuple[int, int | None, int | None]] = [(quality, max_width, max_height)]
    if target_bytes is not None:
        for q in _build_quality_schedule(quality, min_quality)[1:]:
            attempts.append((q, max_width, max_height))
        floor_q = min(quality, min_quality)
        for dim in _ADAPTIVE_DIMENSIONS:
            eff_w = min(max_width, dim) if max_width is not None else dim
            eff_h = min(max_height, dim) if max_height is not None else dim
            if (eff_w, eff_h) != (max_width, max_height):
                attempts.append((floor_q, eff_w, eff_h))

    chosen_archive: EpubArchive | None = None
    chosen_results: list[CompressedImageResult] = []
    chosen_converted = 0
    chosen_recompressed = 0
    chosen_skipped = 0
    chosen_quality = quality
    chosen_dim: int | None = max_height or max_width
    target_met = True

    idx = 0
    while idx < len(attempts):
        attempt_q, attempt_w, attempt_h = attempts[idx]
        cand_archive, res, conv, recomp, skip = _optimize_pass(
            source_archive,
            opf_path,
            quality=attempt_q,
            max_width=attempt_w,
            max_height=attempt_h,
            keep_transparent_png=keep_transparent_png,
            cover_member=cover_member,
            cover_size=cover_size,
        )
        packaged_size = len(cand_archive.to_epub_bytes(strip_os_junk=True))

        chosen_archive = cand_archive
        chosen_results = res
        chosen_converted = conv
        chosen_recompressed = recomp
        chosen_skipped = skip
        chosen_quality = attempt_q
        chosen_dim = attempt_h or attempt_w

        if target_bytes is None or packaged_size <= target_bytes:
            target_met = True
            break
        target_met = False

        # Adaptive skip: when the current archive is far above target_bytes, skip
        # small intermediate quality steps and jump directly to stronger reduction.
        next_idx = idx + 1
        if target_bytes is not None and next_idx < len(attempts):
            overshoot = packaged_size / max(1, target_bytes)
            if overshoot >= 1.6 and attempt_w is None and attempt_h is None:
                # Quality tweaks alone rarely cut size by >40%; jump to first resize step.
                for jump_i in range(next_idx, len(attempts)):
                    if attempts[jump_i][1] is not None or attempts[jump_i][2] is not None:
                        next_idx = jump_i
                        break
            elif overshoot >= 1.35 and (next_idx + 1) < len(attempts):
                next_idx += 1
        idx = next_idx

    assert chosen_archive is not None
    final_size = chosen_archive.write(dest, strip_os_junk=True)
    if target_bytes is not None:
        target_met = final_size <= target_bytes

    audit_after = audit_epub(dest)
    return CompressionReport(
        input_path=str(src),
        output_path=str(dest),
        original_epub_bytes=source_archive.archive_size_bytes,
        final_epub_bytes=final_size,
        quality_used=chosen_quality,
        max_dimension_used=chosen_dim,
        target_mb=max_mb,
        target_met=target_met,
        converted_count=chosen_converted,
        recompressed_count=chosen_recompressed,
        skipped_count=chosen_skipped,
        results=chosen_results,
        audit_after=audit_after,
    )
