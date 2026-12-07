"""Combined multi-stage EPUB optimization pipeline (clean -> fix -> compress)."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pingu_epubforge.core.cover_utils import DEFAULT_COVER_SIZE, parse_cover_size
from pingu_epubforge.core.epub_io import EpubArchive, resolve_output_path
from pingu_epubforge.core.models import (
    CleanReport,
    CompressionReport,
    FixReport,
    ForgePreset,
    ForgeReport,
    LandscapeRotateMode,
    TocPageMode,
)
from pingu_epubforge.tools.auditor import audit_epub
from pingu_epubforge.tools.cleaner import clean_epub
from pingu_epubforge.tools.compressor import compress_epub
from pingu_epubforge.tools.kindle_fixer import fix_epub
from pingu_epubforge.tools.metadata import update_epub_metadata


@dataclass(frozen=True)
class _PresetDefaults:
    """Resolved default option values for a named ``forge`` preset."""

    clean_repeated: bool
    clean_text_headers: bool
    clean_toc: bool
    fix_kindle: bool
    compress: bool
    max_height: int | None
    max_mb: float | None
    cover_size: str
    fit_illustrations: bool
    rotate_landscape: LandscapeRotateMode
    normalize_layout: bool
    toc_page: TocPageMode
    title_page: bool


_FORGE_PRESETS: dict[ForgePreset, _PresetDefaults] = {
    ForgePreset.NONE: _PresetDefaults(
        clean_repeated=False,
        clean_text_headers=False,
        clean_toc=False,
        fix_kindle=True,
        compress=False,
        max_height=None,
        max_mb=None,
        cover_size=DEFAULT_COVER_SIZE,
        fit_illustrations=False,
        rotate_landscape=LandscapeRotateMode.NONE,
        normalize_layout=False,
        toc_page=TocPageMode.NONE,
        title_page=False,
    ),
    ForgePreset.STANDARD: _PresetDefaults(
        clean_repeated=True,
        clean_text_headers=True,
        clean_toc=True,
        fix_kindle=True,
        compress=True,
        max_height=2048,
        max_mb=45.0,
        cover_size="1600x2400",
        fit_illustrations=False,
        rotate_landscape=LandscapeRotateMode.NONE,
        normalize_layout=True,
        toc_page=TocPageMode.STANDALONE,
        title_page=True,
    ),
    ForgePreset.KINDLE: _PresetDefaults(
        clean_repeated=True,
        clean_text_headers=True,
        clean_toc=True,
        fix_kindle=True,
        compress=True,
        max_height=2048,
        max_mb=45.0,
        cover_size=DEFAULT_COVER_SIZE,
        fit_illustrations=False,
        rotate_landscape=LandscapeRotateMode.NONE,
        normalize_layout=True,
        toc_page=TocPageMode.STANDALONE,
        title_page=True,
    ),
    ForgePreset.PINGU: _PresetDefaults(
        clean_repeated=True,
        clean_text_headers=True,
        clean_toc=True,
        fix_kindle=True,
        compress=True,
        max_height=2048,
        max_mb=45.0,
        cover_size=DEFAULT_COVER_SIZE,
        fit_illustrations=False,
        rotate_landscape=LandscapeRotateMode.CCW,
        normalize_layout=True,
        toc_page=TocPageMode.STANDALONE,
        title_page=True,
    ),
}


def _resolve_preset(preset: ForgePreset | str) -> ForgePreset:
    """Validate and normalize a ``ForgePreset`` value."""
    if isinstance(preset, ForgePreset):
        return preset
    try:
        return ForgePreset(preset.strip().lower())
    except ValueError as exc:
        valid = ", ".join(p.value for p in ForgePreset)
        raise ValueError(f"Invalid forge preset '{preset}'. Expected one of: {valid}.") from exc


def _atomic_copy(src: Path, dest: Path) -> int:
    """Copy ``src`` to ``dest`` atomically using a temporary file in ``dest.parent``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".epubforge_out_",
        suffix=".tmp",
        dir=str(dest.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copyfile(src, tmp_path)
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return dest.stat().st_size


def forge_epub(
    input_path: Path | str,
    output_path: Path | str | None = None,
    *,
    preset: ForgePreset | str = ForgePreset.NONE,
    in_place: bool = False,
    clean_repeated: bool | None = None,
    clean_text_headers: bool | None = None,
    min_repeats: int = 5,
    max_area_ratio: float | None = 0.5,
    clean_toc: bool | None = None,
    fix_kindle: bool | None = None,
    compress: bool | None = None,
    quality: int = 82,
    min_quality: int = 65,
    max_width: int | None = None,
    max_height: int | None = None,
    max_mb: float | None = None,
    keep_transparent_png: bool = True,
    cover_size: str | None = None,
    cover_image: Path | str | None = None,
    fit_illustrations: bool | None = None,
    rotate_landscape: LandscapeRotateMode | str | None = None,
    normalize_layout: bool | None = None,
    toc_page: TocPageMode | str | None = None,
    toc_title: str | None = None,
    title_page: bool | None = None,
    rebuild_inline_toc: bool | None = None,
    title: str | None = None,
    author: str | None = None,
    language: str | None = None,
    publisher: str | None = None,
    date: str | None = None,
    description: str | None = None,
    subjects: Sequence[str] | None = None,
    identifier: str | None = None,
    series: str | None = None,
    series_index: str | None = None,
) -> ForgeReport:
    """Run an ordered, non-destructive EPUB optimization pipeline.

    Optional ``preset`` bundles common standardization settings while still allowing
    any explicitly passed argument to override the preset:

    - ``"none"`` *(default)*: conservative defaults (``fix_kindle=True``, everything else opt-in).
    - ``"standard"``: universal e-reader standardization (Apple Books / Kobo / tablets) —
      cleans repeated watermarks, runs Kindle/EPUB structural fixes, normalizes CSS layout,
      builds standalone ``titlepage.xhtml`` + ``contents.xhtml``, strips TOC dot leaders,
      normalizes cover to ``1600x2400`` (2:3), and compresses images (``max_height=2048``,
      ``max_mb=45``). Keeps interior illustrations uncropped and unrotated.
    - ``"kindle"``: same full standardization as ``"standard"`` but targets Kindle's
      ``1600x2560`` (1:1.6) bookshelf cover ratio without rotating artwork.
    - ``"pingu"`` *(author's opinionated signature preset)*: everything in ``"kindle"``
      **plus** 90° CCW rotation of horizontal/landscape interior spreads
      (``rotate_landscape="ccw"``) for full-screen e-reader viewing.

    Stages run in optimal order inside an isolated temporary workspace:
    1. **Clean** (if ``clean_repeated=True``): remove repeated margin/watermark images
       while preserving chapter anchors (before compression avoids wasting work).
    2. **Fix** (if ``fix_kindle=True``): normalize non-ASCII/NFD filenames, repair
       broken NCX/NAV targets & footnote back-links, ensure UTF-8 XML declarations,
       normalize cover/illustrations/layout, and standardize front matter.
    3. **Compress** (if ``compress=True`` or any of ``max_mb`` / ``max_width`` /
       ``max_height`` is set, unless ``compress=False``): convert opaque PNGs to JPEG
       and optimize to target size.

    The final result is written atomically to ``output_path`` (default
    ``<stem>.forged.epub`` unless ``in_place=True``) and verified with
    :func:`audit_epub`.
    """
    resolved_preset = _resolve_preset(preset)
    defaults = _FORGE_PRESETS[resolved_preset]

    eff_clean_repeated = defaults.clean_repeated if clean_repeated is None else clean_repeated
    eff_clean_text_headers = (
        defaults.clean_text_headers if clean_text_headers is None else clean_text_headers
    )
    eff_clean_toc = defaults.clean_toc if clean_toc is None else clean_toc
    eff_fix_kindle = defaults.fix_kindle if fix_kindle is None else fix_kindle
    eff_compress = defaults.compress if compress is None else compress
    eff_max_height = defaults.max_height if max_height is None else max_height
    eff_max_mb = defaults.max_mb if max_mb is None else max_mb
    eff_cover_size = defaults.cover_size if cover_size is None else cover_size
    eff_fit_illustrations = (
        defaults.fit_illustrations if fit_illustrations is None else fit_illustrations
    )
    eff_rotate_landscape: LandscapeRotateMode | str = (
        defaults.rotate_landscape if rotate_landscape is None else rotate_landscape
    )
    eff_normalize_layout = (
        defaults.normalize_layout if normalize_layout is None else normalize_layout
    )
    eff_toc_page: TocPageMode | str = defaults.toc_page if toc_page is None else toc_page
    eff_title_page = defaults.title_page if title_page is None else title_page

    parse_cover_size(eff_cover_size)
    src = Path(input_path)
    if not src.is_file():
        raise FileNotFoundError(f"EPUB file not found: {src}")

    dest = resolve_output_path(
        src,
        Path(output_path) if output_path is not None else None,
        in_place=in_place,
        suffix="forged",
    )

    original_bytes = src.stat().st_size
    if compress is False:
        should_compress = False
    else:
        should_compress = (
            eff_compress
            or eff_max_mb is not None
            or max_width is not None
            or eff_max_height is not None
        )

    clean_report: CleanReport | None = None
    fix_report: FixReport | None = None
    compress_report: CompressionReport | None = None

    with tempfile.TemporaryDirectory(prefix="epubforge_pipeline_") as tmp_dir:
        work_dir = Path(tmp_dir)
        current = src

        if eff_clean_repeated or eff_clean_text_headers:
            stage_clean = work_dir / "stage_1_cleaned.epub"
            clean_report = clean_epub(
                current,
                output_path=stage_clean,
                min_repeats=min_repeats,
                max_area_ratio=max_area_ratio,
                clean_toc=eff_clean_toc and not eff_fix_kindle,
                clean_images=eff_clean_repeated,
                clean_text_headers=eff_clean_text_headers,
            )
            current = stage_clean

        has_meta_overrides = any(
            v is not None
            for v in (
                title,
                author,
                language,
                publisher,
                date,
                description,
                subjects,
                identifier,
                series,
                series_index,
            )
        )
        if has_meta_overrides:
            # Apply metadata before fix/front-matter generation so titlepage.xhtml
            # and contents.xhtml pick up any overridden title, author, or language.
            stage_meta = work_dir / "stage_meta.epub"
            update_epub_metadata(
                current,
                output_path=stage_meta,
                title=title,
                author=author,
                language=language,
                publisher=publisher,
                date=date,
                description=description,
                subjects=subjects,
                identifier=identifier,
                series=series,
                series_index=series_index,
            )
            current = stage_meta

        if eff_fix_kindle:
            stage_fix = work_dir / "stage_2_fixed.epub"
            fix_report = fix_epub(
                current,
                output_path=stage_fix,
                clean_toc=eff_clean_toc,
                cover_size="keep" if (should_compress and cover_image is None) else eff_cover_size,
                cover_image=cover_image,
                fit_illustrations=eff_fit_illustrations,
                rotate_landscape=eff_rotate_landscape,
                normalize_layout=eff_normalize_layout,
                toc_page=eff_toc_page,
                toc_title=toc_title,
                title_page=eff_title_page,
                rebuild_inline_toc=rebuild_inline_toc,
            )
            current = stage_fix

        if should_compress:
            stage_compress = work_dir / "stage_3_compressed.epub"
            compress_report = compress_epub(
                current,
                output_path=stage_compress,
                quality=quality,
                max_width=max_width,
                max_height=eff_max_height,
                max_mb=eff_max_mb,
                min_quality=min_quality,
                keep_transparent_png=keep_transparent_png,
                cover_size=eff_cover_size,
            )
            current = stage_compress

        if current == src:
            # No stage ran: still re-package cleanly per EPUB container rules.
            if eff_clean_toc:
                stage_toc = work_dir / "stage_toc.epub"
                clean_report = clean_epub(
                    current,
                    output_path=stage_toc,
                    min_repeats=max(min_repeats, 2),
                    clean_images=False,
                    clean_toc=True,
                )
                current = stage_toc
            else:
                stage_repack = work_dir / "stage_repack.epub"
                EpubArchive.from_path(src).write(stage_repack, strip_os_junk=True)
                current = stage_repack

        final_bytes = _atomic_copy(current, dest)

    audit_after = audit_epub(dest)
    return ForgeReport(
        input_path=str(src),
        output_path=str(dest),
        original_epub_bytes=original_bytes,
        final_epub_bytes=final_bytes,
        clean_report=clean_report,
        fix_report=fix_report,
        compress_report=compress_report,
        audit_after=audit_after,
        preset=resolved_preset.value,
    )
