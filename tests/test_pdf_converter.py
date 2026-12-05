"""Unit tests for the geometric PDF-to-EPUB converter."""

from __future__ import annotations

import builtins
import zipfile
from pathlib import Path
from typing import Any

import pytest

from pingu_epubforge.tools.pdf_converter import pdf_to_epub


def test_pdf_to_epub_geometric_conversion_end_to_end(
    synthetic_novel_pdf: Path,
    tmp_path: Path,
) -> None:
    """pdf_to_epub crops margins, filters images, merges lines, splits chapters & passes audit."""
    out_epub = tmp_path / "converted_novel.epub"
    report = pdf_to_epub(synthetic_novel_pdf, output_path=out_epub, language="en")

    assert out_epub.is_file()
    assert report.title == "Synthetic Novel"
    assert report.author == "Example Author"
    assert report.page_count == 4
    assert report.chapter_count == 2
    assert report.paragraph_count == 4
    assert report.illustrations_kept == 1
    assert report.images_discarded_repeated == 4
    assert report.images_discarded_small == 1
    assert report.audit_after.is_valid is True
    assert report.audit_after.errors == []
    assert report.audit_after.warnings == []

    with zipfile.ZipFile(out_epub, "r") as zf:
        names = set(zf.namelist())
        assert "OEBPS/chapter_001.xhtml" in names
        assert "OEBPS/chapter_002.xhtml" in names
        assert "OEBPS/illustration_001.xhtml" in names
        assert "OEBPS/images/illustration_001.jpg" in names

        ch1 = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        # Margin header and printed page number must be excluded.
        assert "SYNTHETIC HEADER" not in ch1
        # Hyphenated wrapped word must be reconstructed cleanly.
        assert "adipiscing elit, sed do eiusmod tempor incididunt ut labore." in ch1
        assert "Second paragraph starts with indentation and continues cleanly" in ch1
        assert "Third paragraph on the second page finishes Chapter 1." in ch1

        ch2 = zf.read("OEBPS/chapter_002.xhtml").decode("utf-8")
        assert "Chapter 2: Continuation" in ch2
        assert "Ut enim ad minim veniam" in ch2

        ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
        assert "Chapter 1: Opening" in ncx
        assert "Chapter 2: Continuation" in ncx

        nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
        assert "Chapter 1: Opening" in nav
        assert "Chapter 2: Continuation" in nav


def test_pdf_to_epub_metadata_overrides_and_validation(
    synthetic_novel_pdf: Path,
    tmp_path: Path,
) -> None:
    """Explicit title/author/lang overrides apply and invalid parameters raise ValueError."""
    report = pdf_to_epub(
        synthetic_novel_pdf,
        output_path=tmp_path / "custom_meta.epub",
        title="Custom Title",
        author="Custom Author",
        language="es",
    )
    assert report.title == "Custom Title"
    assert report.author == "Custom Author"
    assert report.language == "es"
    assert report.audit_after.is_valid is True

    with pytest.raises(FileNotFoundError):
        pdf_to_epub(tmp_path / "nonexistent.pdf")
    with pytest.raises(ValueError, match="margin_top_ratio"):
        pdf_to_epub(synthetic_novel_pdf, margin_top_ratio=0.5)
    with pytest.raises(ValueError, match="margin_left_ratio"):
        pdf_to_epub(synthetic_novel_pdf, margin_left_ratio=-0.1)
    with pytest.raises(ValueError, match="min_illustration_area_ratio"):
        pdf_to_epub(synthetic_novel_pdf, min_illustration_area_ratio=0.0)
    with pytest.raises(ValueError, match="repeated_image_threshold"):
        pdf_to_epub(synthetic_novel_pdf, repeated_image_threshold=1)


def test_pdf_to_epub_missing_pymupdf_raises_helpful_import_error(
    synthetic_novel_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When optional [pdf] extra is absent, pdf_to_epub raises an actionable ImportError."""
    import importlib

    real_import_module = importlib.import_module

    def _fake_import(name: str, package: str | None = None) -> Any:
        if name == "pymupdf":
            raise ModuleNotFoundError("No module named 'pymupdf'")
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", _fake_import)
    _ = builtins  # keep typing clean

    with pytest.raises(ImportError, match=r"pingu-epubforge\[pdf\]"):
        pdf_to_epub(synthetic_novel_pdf)


def test_pdf_to_epub_mid_chapter_illustration_does_not_duplicate_toc(
    tmp_path: Path,
) -> None:
    """Mid-chapter illustrations keep reading order without adding duplicate TOC entries."""
    from conftest import make_dummy_image_bytes

    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "mid_illus.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Illustration Flow Test", "author": "Example Author"})

    illus = make_dummy_image_bytes(420, 620, (50, 100, 150))

    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 110), "Chapter 1: Journey", fontsize=18)
    p1.insert_text(
        (72, 160), "Part of the prose starts with the word Part in normal body.", fontsize=11
    )

    p2 = doc.new_page(width=595, height=842)
    p2.insert_image(pymupdf.Rect(60, 80, 535, 760), stream=illus)

    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((72, 120), "Continuation after illustration stays in Chapter 1.", fontsize=11)

    doc.save(str(pdf_path))
    doc.close()

    out_epub = tmp_path / "mid_illus.epub"
    report = pdf_to_epub(pdf_path, output_path=out_epub)

    assert report.chapter_count == 1
    assert report.illustrations_kept == 1
    assert report.audit_after.is_valid is True

    with zipfile.ZipFile(out_epub, "r") as zf:
        ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
        assert ncx.count("<navPoint ") == 1
        assert "Chapter 1: Journey" in ncx
        assert "Part of the prose" not in ncx
