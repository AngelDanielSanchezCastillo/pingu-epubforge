"""Unit tests for EPUB metadata reading, updating, and PDF metadata defaults."""

from __future__ import annotations

import datetime
import zipfile
from pathlib import Path

import pytest

from pingu_epubforge.tools.forge import forge_epub
from pingu_epubforge.tools.metadata import read_epub_metadata, update_epub_metadata
from pingu_epubforge.tools.pdf_converter import pdf_to_epub


def test_read_and_partial_update_epub_metadata(valid_epub: Path, tmp_path: Path) -> None:
    """Updating selected metadata fields leaves untouched fields intact and syncs toc.ncx."""
    initial = read_epub_metadata(valid_epub)
    assert initial.title == "Sample Synthetic Book"
    assert initial.author == "Example Author"
    assert initial.language == "en"
    assert initial.series is None

    out_epub = tmp_path / "updated_meta.epub"
    report = update_epub_metadata(
        valid_epub,
        output_path=out_epub,
        title="Renamed Synthetic Title",
        publisher="Independent Press",
        date="2026-12-04",
        description="A synthetic book synopsis for automated testing.",
        subjects=["Fiction", "Adventure"],
        series="Sample Chronicles",
        series_index="2",
    )

    assert report.audit_after is not None
    assert report.audit_after.is_valid is True
    assert "title" in report.updated_fields
    assert "author" not in report.updated_fields

    # Unspecified fields (author, language) remain untouched.
    after = read_epub_metadata(out_epub)
    assert after.title == "Renamed Synthetic Title"
    assert after.author == "Example Author"
    assert after.language == "en"
    assert after.publisher == "Independent Press"
    assert after.date == "2026-12-04"
    assert after.description == "A synthetic book synopsis for automated testing."
    assert after.subjects == ["Fiction", "Adventure"]
    assert after.series == "Sample Chronicles"
    assert after.series_index == "2"

    # toc.ncx docTitle is synchronized with the new title.
    with zipfile.ZipFile(out_epub, "r") as zf:
        ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
        assert "<docTitle><text>Renamed Synthetic Title</text></docTitle>" in ncx
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'name="calibre:series" content="Sample Chronicles"' in opf
        assert 'property="belongs-to-collection"' in opf

    # clear_subjects removes all subject tags cleanly.
    cleared = update_epub_metadata(
        out_epub,
        output_path=tmp_path / "cleared_subjects.epub",
        clear_subjects=True,
    )
    assert cleared.metadata_after.subjects == []
    assert cleared.audit_after is not None
    assert cleared.audit_after.is_valid is True


def test_pdf_to_epub_metadata_defaults_and_full_overrides(tmp_path: Path) -> None:
    """pdf2epub uses safe defaults (today's date, Unknown Author) and writes full overrides."""
    pymupdf = pytest.importorskip("pymupdf")

    pdf_path = tmp_path / "my_synthetic_novel.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 110), "Chapter 1", fontsize=18)
    p1.insert_text((72, 160), "Lorem ipsum dolor sit amet.", fontsize=11)
    doc.save(str(pdf_path))
    doc.close()

    # 1. Default metadata when PDF has blank metadata (never leaks OS username)
    out_default = tmp_path / "pdf_defaults.epub"
    pdf_to_epub(pdf_path, output_path=out_default)
    meta_def = read_epub_metadata(out_default)
    assert meta_def.title == "my synthetic novel"
    assert meta_def.author == "Unknown Author"
    assert meta_def.date == datetime.date.today().isoformat()

    # 2. Explicit full metadata overrides on pdf2epub
    out_full = tmp_path / "pdf_full_meta.epub"
    rep = pdf_to_epub(
        pdf_path,
        output_path=out_full,
        title="Complete Edition",
        author="Jane Example",
        language="es",
        publisher="Open Press",
        date="2026-01-15",
        description="Synthetic synopsis.",
        subjects=["Fantasy", "Light Novel"],
        series="Example Saga",
        series_index="1",
        identifier="urn:isbn:9780000000001",
    )
    assert rep.audit_after.is_valid is True

    meta_full = read_epub_metadata(out_full)
    assert meta_full.title == "Complete Edition"
    assert meta_full.author == "Jane Example"
    assert meta_full.language == "es"
    assert meta_full.publisher == "Open Press"
    assert meta_full.date == "2026-01-15"
    assert meta_full.description == "Synthetic synopsis."
    assert meta_full.subjects == ["Fantasy", "Light Novel"]
    assert meta_full.series == "Example Saga"
    assert meta_full.series_index == "1"
    assert meta_full.identifier == "urn:isbn:9780000000001"


def test_forge_optional_metadata_override_preserves_unspecified_fields(
    valid_epub: Path,
    tmp_path: Path,
) -> None:
    """forge_epub preserves existing EPUB metadata by default and overrides only given fields."""
    out_keep = tmp_path / "forged_keep_meta.epub"
    forge_epub(valid_epub, output_path=out_keep, fix_kindle=True)
    kept = read_epub_metadata(out_keep)
    assert kept.title == "Sample Synthetic Book"
    assert kept.author == "Example Author"

    out_override = tmp_path / "forged_override_meta.epub"
    rep = forge_epub(
        valid_epub,
        output_path=out_override,
        fix_kindle=True,
        title="Forged Custom Title",
        series="Forged Series",
        series_index="3",
    )
    assert rep.audit_after.is_valid is True
    over = read_epub_metadata(out_override)
    assert over.title == "Forged Custom Title"
    assert over.author == "Example Author"
    assert over.series == "Forged Series"
    assert over.series_index == "3"
