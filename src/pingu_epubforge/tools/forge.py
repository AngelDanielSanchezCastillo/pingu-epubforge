"""Combined multi-stage EPUB optimization pipeline (clean -> fix -> compress)."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from pingu_epubforge.core.epub_io import EpubArchive, resolve_output_path
from pingu_epubforge.core.models import (
    CleanReport,
    CompressionReport,
    FixReport,
    ForgeReport,
)
from pingu_epubforge.tools.auditor import audit_epub
from pingu_epubforge.tools.cleaner import clean_epub
from pingu_epubforge.tools.compressor import compress_epub
from pingu_epubforge.tools.kindle_fixer import fix_epub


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
    in_place: bool = False,
    clean_repeated: bool = False,
    min_repeats: int = 5,
    max_area_ratio: float | None = 0.5,
    clean_toc: bool = False,
    fix_kindle: bool = True,
    compress: bool = False,
    quality: int = 82,
    min_quality: int = 65,
    max_width: int | None = None,
    max_height: int | None = None,
    max_mb: float | None = None,
    keep_transparent_png: bool = True,
) -> ForgeReport:
    """Run an ordered, non-destructive EPUB optimization pipeline.

    Stages run in optimal order inside an isolated temporary workspace:
    1. **Clean** (if ``clean_repeated=True``): remove repeated margin/watermark images
       while preserving chapter anchors (before compression avoids wasting work).
    2. **Fix** (if ``fix_kindle=True``): normalize non-ASCII/NFD filenames, repair
       broken NCX/NAV targets & footnote back-links, ensure UTF-8 XML declarations,
       and optionally strip TOC dot leaders.
    3. **Compress** (if ``compress=True`` or any of ``max_mb`` / ``max_width`` /
       ``max_height`` is set): convert opaque PNGs to JPEG and optimize to target size.

    The final result is written atomically to ``output_path`` (default
    ``<stem>.forged.epub`` unless ``in_place=True``) and verified with
    :func:`audit_epub`.
    """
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
    should_compress = (
        compress or max_mb is not None or max_width is not None or max_height is not None
    )

    clean_report: CleanReport | None = None
    fix_report: FixReport | None = None
    compress_report: CompressionReport | None = None

    with tempfile.TemporaryDirectory(prefix="epubforge_pipeline_") as tmp_dir:
        work_dir = Path(tmp_dir)
        current = src

        if clean_repeated:
            stage_clean = work_dir / "stage_1_cleaned.epub"
            clean_report = clean_epub(
                current,
                output_path=stage_clean,
                min_repeats=min_repeats,
                max_area_ratio=max_area_ratio,
                clean_toc=clean_toc and not fix_kindle,
            )
            current = stage_clean

        if fix_kindle:
            stage_fix = work_dir / "stage_2_fixed.epub"
            fix_report = fix_epub(
                current,
                output_path=stage_fix,
                clean_toc=clean_toc,
            )
            current = stage_fix

        if should_compress:
            stage_compress = work_dir / "stage_3_compressed.epub"
            compress_report = compress_epub(
                current,
                output_path=stage_compress,
                quality=quality,
                max_width=max_width,
                max_height=max_height,
                max_mb=max_mb,
                min_quality=min_quality,
                keep_transparent_png=keep_transparent_png,
            )
            current = stage_compress

        if current == src:
            # No stage ran: still re-package cleanly per EPUB container rules.
            if clean_toc:
                stage_toc = work_dir / "stage_toc.epub"
                clean_report = clean_epub(
                    current,
                    output_path=stage_toc,
                    min_repeats=max(min_repeats, 2),
                    hashes=[],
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
    )
