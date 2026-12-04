"""Unit tests for core EPUB container I/O and safe packaging."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from pingu_epubforge.core.epub_io import (
    EPUB_MIMETYPE_BYTES,
    EpubArchive,
    extract_epub,
    is_os_junk,
    resolve_output_path,
)


def test_is_os_junk_detection() -> None:
    """OS metadata artifacts are identified accurately without false positives."""
    assert is_os_junk(".DS_Store")
    assert is_os_junk("OEBPS/.DS_Store")
    assert is_os_junk("__MACOSX/OEBPS/chapter1.xhtml")
    assert is_os_junk("OEBPS/._chapter1.xhtml")
    assert is_os_junk("OEBPS/Thumbs.db")

    assert not is_os_junk("mimetype")
    assert not is_os_junk("OEBPS/content.opf")
    assert not is_os_junk("OEBPS/images/sample.png")


def test_resolve_output_path_modes(tmp_path: Path) -> None:
    """Output path resolution defaults to non-destructive suffixed files."""
    src = tmp_path / "book.epub"

    assert resolve_output_path(src, suffix="fixed") == tmp_path / "book.fixed.epub"
    custom = tmp_path / "custom.epub"
    assert resolve_output_path(src, custom, suffix="fixed") == custom
    assert resolve_output_path(src, in_place=True, suffix="fixed") == src

    with pytest.raises(ValueError, match="in_place"):
        resolve_output_path(src, custom, in_place=True)


def test_epub_archive_write_enforces_spec_and_strips_junk(
    epub_with_kindle_issues: Path,
    tmp_path: Path,
) -> None:
    """Writing an archive puts mimetype first uncompressed and removes OS junk."""
    archive = EpubArchive.from_path(epub_with_kindle_issues)
    assert "OEBPS/.DS_Store" in archive.files

    out_path = tmp_path / "repacked.epub"
    written_size = archive.write(out_path, strip_os_junk=True)
    assert written_size == out_path.stat().st_size

    with zipfile.ZipFile(out_path, "r") as zf:
        infos = zf.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == EPUB_MIMETYPE_BYTES
        assert "OEBPS/.DS_Store" not in zf.namelist()


def test_extract_epub_unpacks_and_blocks_zip_slip(valid_epub: Path, tmp_path: Path) -> None:
    """extract_epub unpacks valid archives and rejects path-traversal entries."""
    extracted = extract_epub(valid_epub, tmp_path / "unpacked")
    assert (extracted / "OEBPS" / "content.opf").is_file()

    malicious_zip = tmp_path / "malicious.epub"
    with zipfile.ZipFile(malicious_zip, "w") as zf:
        zf.writestr("../escape.txt", b"blocked")

    with pytest.raises(ValueError, match="Unsafe archive member path"):
        extract_epub(malicious_zip, tmp_path / "safe_dest")
