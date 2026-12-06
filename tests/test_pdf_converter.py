"""Unit tests for the geometric PDF-to-EPUB converter."""

from __future__ import annotations

import builtins
import zipfile
from pathlib import Path
from typing import Any

import pytest

from pingu_epubforge.tools.pdf_converter import (
    _normalize_tracked_text,
    pdf_to_epub,
)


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


def test_normalize_tracked_text_collapses_wide_tracking_and_protects_prose() -> None:
    """Wide-tracked sequences collapse cleanly without harming 1-letter words or initials."""
    assert _normalize_tracked_text("A u t o r") == "Autor"
    assert _normalize_tracked_text("C l e a n e r") == "Cleaner"
    assert _normalize_tracked_text("T r a d u c c i ó n") == "Traducción"
    assert _normalize_tracked_text("E D I T O R") == "EDITOR"
    assert _normalize_tracked_text("B e t a R e a d e r") == "Beta Reader"
    assert (
        _normalize_tracked_text("V i s í t a n o s  e n  n u e s t r a  w e b")
        == "Visítanos en nuestra web"
    )

    # Safety: normal Spanish/English 1-letter words, initials, and short acronyms stay intact
    assert (
        _normalize_tracked_text("Juan y Ana van a casa o e intentan algo.")
        == "Juan y Ana van a casa o e intentan algo."
    )
    assert _normalize_tracked_text("I have a book by J. K. Author.") == (
        "I have a book by J. K. Author."
    )
    assert _normalize_tracked_text("Written by A B Author and J R R Author.") == (
        "Written by A B Author and J R R Author."
    )
    assert _normalize_tracked_text("Published in the U S A today.") == (
        "Published in the U S A today."
    )


def test_pdf_to_epub_merges_same_visual_line_fragments_and_tracked_glyphs(
    tmp_path: Path,
) -> None:
    """Single-letter glyphs on one visual line merge into one word; stacked lines stay split."""
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "tracked_credits.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Tracked Credits Test", "author": "Example Author"})

    page = doc.new_page(width=420, height=595)
    page.insert_text((170, 90), "Credits", fontsize=18)

    # 1. Single-letter fragmented glyphs with slight y jitter and wide horizontal tracking
    for idx, ch in enumerate("Autor"):
        y_jitter = 135.0 + (0.4 if idx % 2 else 0.0)
        page.insert_text((175.0 + idx * 14.0, y_jitter), ch, fontsize=7)
    # Stacked value directly underneath overlapping horizontally -> MUST stay separate!
    page.insert_text((170.0, 148.0), "Example Writer", fontsize=14)

    # 2. Wide letter-spaced credit label in a single line
    page.insert_text((160.0, 200.0), "C l e a n e r", fontsize=7)
    page.insert_text((160.0, 215.0), "Sample Person", fontsize=14)

    # 3. Contiguous split URL fragments on the same visual line -> join without spurious spaces
    page.insert_text((130.0, 320.0), "www", fontsize=12)
    page.insert_text((156.0, 320.0), ".example-site", fontsize=12)
    page.insert_text((229.0, 320.0), ".org", fontsize=12)

    doc.save(str(pdf_path))
    doc.close()

    # 1. Default tracking="css": clean words + CSS letter-spacing (.tracked)
    out_css = tmp_path / "tracked_credits_css.epub"
    report_css = pdf_to_epub(pdf_path, output_path=out_css, language="es")

    assert report_css.audit_after.is_valid is True
    with zipfile.ZipFile(out_css, "r") as zf:
        ch1 = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        css = zf.read("OEBPS/styles.css").decode("utf-8")
        assert '<p class="tracked">Autor</p>' in ch1
        assert "<p>A</p>" not in ch1
        assert "<p>Example Writer</p>" in ch1
        assert '<p class="tracked">Cleaner</p>' in ch1
        assert "C l e a n e r" not in ch1
        assert "<p>www.example-site.org</p>" in ch1
        assert "p.tracked" in css
        assert "letter-spacing:" in css

    # 2. tracking="plain": clean words as plain <p> without .tracked class
    out_plain = tmp_path / "tracked_credits_plain.epub"
    report_plain = pdf_to_epub(pdf_path, output_path=out_plain, language="es", tracking="plain")
    assert report_plain.audit_after.is_valid is True
    with zipfile.ZipFile(out_plain, "r") as zf:
        ch1_plain = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        assert "<p>Autor</p>" in ch1_plain
        assert "<p>Cleaner</p>" in ch1_plain
        assert 'class="tracked"' not in ch1_plain
        assert "<p>www.example-site.org</p>" in ch1_plain

    # 3. tracking="keep": merges visual line (never 1-letter-per-row) but preserves literal spaces
    out_keep = tmp_path / "tracked_credits_keep.epub"
    report_keep = pdf_to_epub(pdf_path, output_path=out_keep, language="es", tracking="keep")
    assert report_keep.audit_after.is_valid is True
    with zipfile.ZipFile(out_keep, "r") as zf:
        ch1_keep = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        assert "<p>A u t o r</p>" in ch1_keep
        assert "<p>A</p>" not in ch1_keep
        assert "<p>C l e a n e r</p>" in ch1_keep
        assert 'class="tracked"' not in ch1_keep
        assert "<p>www.example-site.org</p>" in ch1_keep

    # 4. Invalid tracking mode raises ValueError
    with pytest.raises(ValueError, match="Invalid tracking mode"):
        pdf_to_epub(pdf_path, output_path=tmp_path / "bad.epub", tracking="invalid")


def test_pdf_to_epub_rebuilds_and_links_inline_printed_toc(tmp_path: Path) -> None:
    """Printed TOC pages become linked <ol class='inline-toc'> lists without breaking prose."""
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "printed_toc.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Synthetic Book", "author": "Example Author"})

    # Page 1: Title + printed TOC with dot leaders and page numbers
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 95), "Synthetic Book", fontsize=20)
    p1.insert_text((72, 130), "Contenido", fontsize=14)
    p1.insert_text(
        (72, 155), "Prólogo .................................................. 3", fontsize=11
    )
    p1.insert_text(
        (72, 173), "Capítulo 1 ............................................... 8", fontsize=11
    )
    p1.insert_text(
        (72, 191), "Capítulo 2 .............................................. 16", fontsize=11
    )
    p1.insert_text(
        (72, 209), "Extra ................................................... 30", fontsize=11
    )
    p1.insert_text((72, 260), "Nota introductoria fuera del índice.", fontsize=11)

    # Page 2: Prologue with ellipsis dialogue (must NOT be misclassified as TOC)
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 100), "Prólogo", fontsize=18)
    p2.insert_text((72, 145), "-Espera... 3 segundos más, por favor.", fontsize=11)
    p2.insert_text((72, 175), '"... No estoy seguro de esto."', fontsize=11)

    # Page 3: Chapter 1
    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((72, 100), "Capítulo 1 — El Comienzo", fontsize=18)
    p3.insert_text((72, 145), "Primera línea del capítulo uno.", fontsize=11)

    # Page 4: Chapter 2
    p4 = doc.new_page(width=595, height=842)
    p4.insert_text((72, 100), "Capítulo 2", fontsize=18)
    p4.insert_text((72, 145), "Primera línea del capítulo dos.", fontsize=11)

    doc.save(str(pdf_path))
    doc.close()

    # 1. Default: toc_page="standalone" + title_page=True -> dedicated titlepage & contents
    out_epub = tmp_path / "printed_toc.epub"
    report = pdf_to_epub(pdf_path, output_path=out_epub, language="es")

    assert report.audit_after.is_valid is True
    assert report.has_title_page is True
    assert report.toc_page_source == "printed"
    assert report.toc_page_title == "Contenido"
    assert report.toc_title_fallback_used is False
    assert report.inline_toc_blocks_rebuilt == 1
    assert report.inline_toc_entries_linked == 3
    # Prólogo + Capítulo 1 + Capítulo 2 = 3 real chapters (front-matter title moved to titlepage)
    assert report.chapter_count == 3

    with zipfile.ZipFile(out_epub, "r") as zf:
        names = set(zf.namelist())
        assert "OEBPS/titlepage.xhtml" in names
        assert "OEBPS/contents.xhtml" in names

        tp = zf.read("OEBPS/titlepage.xhtml").decode("utf-8")
        assert 'class="title-page"' in tp
        assert "Synthetic Book" in tp

        contents = zf.read("OEBPS/contents.xhtml").decode("utf-8")
        assert '<h1 id="contents-heading">Contenido</h1>' in contents
        assert '<ol class="inline-toc">' in contents
        assert '<li><a href="chapter_002.xhtml">Prólogo</a></li>' in contents
        assert '<li><a href="chapter_003.xhtml">Capítulo 1</a></li>' in contents
        assert '<li><a href="chapter_004.xhtml">Capítulo 2</a></li>' in contents
        assert "<li>Extra</li>" in contents
        assert "........" not in contents

        # Remaining front-matter note stays cleanly separated from title & TOC
        ch1 = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        assert "<p>Nota introductoria fuera del índice.</p>" in ch1
        assert "inline-toc" not in ch1

        # EPUB 3 landmarks reference titlepage and contents
        nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
        assert 'epub:type="landmarks"' in nav
        assert 'epub:type="titlepage" href="titlepage.xhtml"' in nav
        assert 'epub:type="toc" href="contents.xhtml"' in nav

        # Dialogue with ellipses in Prologue must be intact
        ch2 = zf.read("OEBPS/chapter_002.xhtml").decode("utf-8")
        assert "-Espera... 3 segundos más, por favor." in ch2
        assert '"... No estoy seguro de esto."' in ch2
        assert "inline-toc" not in ch2

    # 2. Inline mode with --no-title-page: keeps TOC embedded in original chapter
    out_inline = tmp_path / "printed_toc_inline.epub"
    report_inline = pdf_to_epub(
        pdf_path,
        output_path=out_inline,
        language="es",
        toc_page="inline",
        title_page=False,
    )
    assert report_inline.audit_after.is_valid is True
    assert report_inline.has_title_page is False
    assert report_inline.toc_page_source == "inline"
    assert report_inline.inline_toc_blocks_rebuilt == 1
    assert report_inline.inline_toc_entries_linked == 3
    with zipfile.ZipFile(out_inline, "r") as zf:
        assert "OEBPS/titlepage.xhtml" not in zf.namelist()
        assert "OEBPS/contents.xhtml" not in zf.namelist()
        ch1_inline = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        assert "<h2>Contenido</h2>" in ch1_inline
        assert '<ol class="inline-toc">' in ch1_inline

    # 3. Opt-out: toc_page="none" + title_page=False
    out_disabled = tmp_path / "printed_toc_disabled.epub"
    report_off = pdf_to_epub(
        pdf_path,
        output_path=out_disabled,
        language="es",
        toc_page="none",
        title_page=False,
    )
    assert report_off.audit_after.is_valid is True
    assert report_off.toc_page_source == "none"
    assert report_off.inline_toc_blocks_rebuilt == 0
    assert report_off.inline_toc_entries_linked == 0
    with zipfile.ZipFile(out_disabled, "r") as zf:
        ch1_off = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        assert '<ol class="inline-toc">' not in ch1_off


def test_pdf_to_epub_generates_standalone_toc_when_pdf_has_no_printed_toc(
    synthetic_novel_pdf: Path,
    tmp_path: Path,
) -> None:
    """PDFs without a printed TOC get a generated clickable contents.xhtml + language fallback."""
    out_es = tmp_path / "generated_toc_es.epub"
    rep_es = pdf_to_epub(synthetic_novel_pdf, output_path=out_es, language="es")
    assert rep_es.audit_after.is_valid is True
    assert rep_es.has_title_page is True
    assert rep_es.toc_page_source == "generated"
    assert rep_es.toc_page_title == "Contenido"
    assert rep_es.toc_title_fallback_used is True
    assert rep_es.inline_toc_entries_linked == 2

    out_custom = tmp_path / "generated_toc_custom.epub"
    rep_custom = pdf_to_epub(
        synthetic_novel_pdf,
        output_path=out_custom,
        language="es",
        toc_title="Índice General",
    )
    assert rep_custom.toc_page_title == "Índice General"
    assert rep_custom.toc_title_fallback_used is False
    with zipfile.ZipFile(out_custom, "r") as zf:
        contents = zf.read("OEBPS/contents.xhtml").decode("utf-8")
        assert "Índice General" in contents
        assert 'href="chapter_001.xhtml"' in contents
        assert 'href="chapter_002.xhtml"' in contents


def test_pdf_to_epub_does_not_duplicate_title_on_preamble_and_detects_numbered_prologue(
    tmp_path: Path,
) -> None:
    """Implicit preambles skip duplicate <h1> title; 'Prólogo I - ...' splits as real chapter."""
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "preamble_and_prologue.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Synthetic Chronicle", "author": "Example Author"})

    # Page 1: Unheaded credits/preamble note before chapters start
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 140), "Nota de créditos antes del primer capítulo.", fontsize=11)

    # Page 2: Numbered standalone section ("Prólogo I - El Despertar") at bold body size
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 100), "Prólogo I - El Despertar", fontsize=11, fontname="hebo")
    p2.insert_text((72, 140), "Primer párrafo del prólogo numerado.", fontsize=11)

    # Page 3: Chapter 1
    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((72, 100), "Capítulo 1", fontsize=18)
    p3.insert_text((72, 140), "Texto del primer capítulo.", fontsize=11)

    doc.save(str(pdf_path))
    doc.close()

    out_epub = tmp_path / "preamble_and_prologue.epub"
    report = pdf_to_epub(pdf_path, output_path=out_epub, language="es")

    assert report.audit_after.is_valid is True
    assert report.has_title_page is True
    # Only the 2 real chapters ("Prólogo I - El Despertar" and "Capítulo 1")
    assert report.chapter_count == 2

    with zipfile.ZipFile(out_epub, "r") as zf:
        tp = zf.read("OEBPS/titlepage.xhtml").decode("utf-8")
        assert "Synthetic Chronicle" in tp

        ch1 = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        assert "Nota de créditos antes del primer capítulo." in ch1
        assert "<h1" not in ch1

        ch2 = zf.read("OEBPS/chapter_002.xhtml").decode("utf-8")
        assert "Prólogo I - El Despertar</h1>" in ch2

        contents = zf.read("OEBPS/contents.xhtml").decode("utf-8")
        assert "Synthetic Chronicle" not in contents
        assert "Prólogo I - El Despertar" in contents
        assert "Capítulo 1" in contents


def test_pdf_to_epub_strips_xml_forbidden_control_chars(tmp_path: Path) -> None:
    """XML 1.0 illegal control characters (e.g. \\x01, \\x15) are stripped during extraction."""
    from pingu_epubforge.tools.pdf_converter import _sanitize_xml_text

    assert _sanitize_xml_text("Hello\x01World\x15!\x00\x7f\t\n") == "HelloWorld!\t\n"

    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "ctrl_chars.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Chapter 1", fontsize=18)
    page.insert_text((72, 140), "Clean\x01text\x15without control chars.", fontsize=11)
    doc.save(str(pdf_path))
    doc.close()

    out_epub = tmp_path / "ctrl_chars.epub"
    report = pdf_to_epub(pdf_path, output_path=out_epub, language="en")
    assert report.audit_after.is_valid is True
    assert report.audit_after.errors == []
