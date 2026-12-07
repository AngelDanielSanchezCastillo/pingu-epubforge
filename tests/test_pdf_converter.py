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


def test_pdf_to_epub_strips_running_headers_footers_and_page_numbers(tmp_path: Path) -> None:
    """Running headers/footers and page numbers inside 8%-16% margin bands are removed."""
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "running_headers.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Synthetic Manual", "author": "Example Author"})

    for idx in range(1, 7):
        page = doc.new_page(width=595, height=842)
        # Running header at y=95 (~11.3% of 842, inside the 0.07 crop!)
        page.insert_text((72, 95), "SYNTHETIC RUNNING HEADER", fontsize=9)
        if idx in {1, 4}:
            page.insert_text((72, 160), f"Chapter {1 if idx == 1 else 2}", fontsize=18)
        page.insert_text(
            (72, 220),
            f"Legitimate body paragraph on page {idx} with normal prose.",
            fontsize=11,
        )
        # Running footer and bare page number at y=755 (~89.7% of 842, inside bottom 0.07 crop!)
        page.insert_text((72, 745), f"Synthetic Footer — {idx}", fontsize=9)
        page.insert_text((290, 765), f"- {idx} -", fontsize=9)

    doc.save(str(pdf_path))
    doc.close()

    out_clean = tmp_path / "headers_cleaned.epub"
    rep_clean = pdf_to_epub(
        pdf_path, output_path=out_clean, language="en", clean_headers_footers=True
    )
    assert rep_clean.audit_after.is_valid is True
    assert rep_clean.headers_footers_removed >= 18

    with zipfile.ZipFile(out_clean, "r") as zf:
        all_text = "\n".join(
            zf.read(n).decode("utf-8") for n in zf.namelist() if n.endswith(".xhtml")
        )
        assert "SYNTHETIC RUNNING HEADER" not in all_text
        assert "Synthetic Footer" not in all_text
        assert "- 1 -" not in all_text
        assert "Legitimate body paragraph on page 1" in all_text
        assert "Legitimate body paragraph on page 6" in all_text

    # Opt-out preserves raw lines inside the margin crop
    out_raw = tmp_path / "headers_kept.epub"
    rep_raw = pdf_to_epub(pdf_path, output_path=out_raw, language="en", clean_headers_footers=False)
    assert rep_raw.headers_footers_removed == 0


def test_pdf_to_epub_uses_native_outline_and_respects_outline_depth(tmp_path: Path) -> None:
    """Native PDF bookmarks (doc.get_toc()) split chapters cleanly with auto and explicit depth."""
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "outlined_manual.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Course Manual", "author": "Example Author"})

    # 4 pages where headings use normal body font size (11pt) so font heuristic alone fails.
    outline_specs = [
        (1, "Part 1: Foundations", 1),
        (2, "Lesson 1.1: Basics", 2),
        (2, "Lesson 1.2: Practice", 3),
        (3, "Subtopic 1.2.1: Detail", 3),
        (1, "Part 2: Advanced", 4),
    ]
    for p_idx in range(1, 5):
        page = doc.new_page(width=595, height=842)
        if p_idx == 1:
            page.insert_text((72, 120), "Part 1: Foundations", fontsize=11)
            page.insert_text((72, 160), "Introductory content for part one.", fontsize=11)
        elif p_idx == 2:
            page.insert_text((72, 120), "Lesson 1.1: Basics", fontsize=11)
            page.insert_text((72, 160), "Core concepts of lesson one.", fontsize=11)
        elif p_idx == 3:
            page.insert_text((72, 120), "Lesson 1.2: Practice", fontsize=11)
            page.insert_text((72, 160), "Practice exercises text.", fontsize=11)
            page.insert_text((72, 240), "Subtopic 1.2.1: Detail", fontsize=11)
            page.insert_text((72, 280), "Detailed notes text.", fontsize=11)
        else:
            page.insert_text((72, 120), "Part 2: Advanced", fontsize=11)
            page.insert_text((72, 160), "Advanced topics text.", fontsize=11)

    doc.set_toc(outline_specs)
    doc.save(str(pdf_path))
    doc.close()

    # Auto mode picks L1 + L2 (4 chapters, excludes L3 subtopic)
    out_auto = tmp_path / "outlined_auto.epub"
    rep_auto = pdf_to_epub(pdf_path, output_path=out_auto, language="en")
    assert rep_auto.audit_after.is_valid is True
    assert rep_auto.outline_chapters_used == 4
    assert rep_auto.chapter_count == 4

    # Explicit outline_depth=1 picks only L1 (2 chapters)
    out_d1 = tmp_path / "outlined_d1.epub"
    rep_d1 = pdf_to_epub(pdf_path, output_path=out_d1, language="en", outline_depth=1)
    assert rep_d1.outline_chapters_used == 2
    assert rep_d1.chapter_count == 2

    # Explicit outline_depth=3 includes L1+L2+L3 (5 chapters)
    out_d3 = tmp_path / "outlined_d3.epub"
    rep_d3 = pdf_to_epub(pdf_path, output_path=out_d3, language="en", outline_depth=3)
    assert rep_d3.outline_chapters_used == 5
    assert rep_d3.chapter_count == 5

    # Explicit outline_depth=0 disables native outline
    out_d0 = tmp_path / "outlined_d0.epub"
    rep_d0 = pdf_to_epub(pdf_path, output_path=out_d0, language="en", outline_depth=0)
    assert rep_d0.outline_chapters_used == 0


def test_pdf_to_epub_auto_renders_composite_vector_and_text_over_image_covers(
    tmp_path: Path,
) -> None:
    """Page 1 falls back to high-DPI rendering for text-over-image, mosaic, and vector covers."""
    pymupdf = pytest.importorskip("pymupdf")
    import io

    from PIL import Image

    def _make_png(w: int, h: int, color: tuple[int, int, int]) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (w, h), color).save(buf, format="PNG")
        return buf.getvalue()

    # Case 1: Full-bleed background image + >120 chars of overlaid cover text
    pdf1 = tmp_path / "cover_text_over_bg.pdf"
    d1 = pymupdf.open()
    p0 = d1.new_page(width=595, height=842)
    p0.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=_make_png(400, 600, (40, 60, 120)))
    p0.insert_text((72, 200), "SYNTHETIC COMPREHENSIVE EDITION GUIDE", fontsize=22)
    p0.insert_text(
        (72, 260),
        "A detailed multi-line subtitle explaining the scope of this synthetic guide "
        "for automated verification of overlaid cover text detection.",
        fontsize=12,
    )
    p1 = d1.new_page(width=595, height=842)
    p1.insert_text((72, 100), "Chapter 1", fontsize=18)
    p1.insert_text((72, 140), "Body prose in chapter one.", fontsize=11)
    d1.save(str(pdf1))
    d1.close()

    rep1 = pdf_to_epub(pdf1, output_path=tmp_path / "c1.epub", language="en")
    assert rep1.audit_after.is_valid is True
    assert rep1.has_cover is True
    assert rep1.cover_source == "rendered_page"
    assert rep1.illustrations_kept == 0

    # Case 2: Mosaic cover made of 3 separate small tiles (each < 0.45, sum >= 0.15)
    pdf2 = tmp_path / "cover_mosaic.pdf"
    d2 = pymupdf.open()
    p0 = d2.new_page(width=595, height=842)
    p0.insert_image(pymupdf.Rect(40, 40, 260, 300), stream=_make_png(220, 260, (180, 50, 50)))
    p0.insert_image(pymupdf.Rect(300, 40, 540, 300), stream=_make_png(240, 260, (50, 180, 50)))
    p0.insert_image(pymupdf.Rect(140, 340, 440, 600), stream=_make_png(300, 260, (50, 50, 180)))
    p1 = d2.new_page(width=595, height=842)
    p1.insert_text((72, 100), "Chapter 1", fontsize=18)
    p1.insert_text((72, 140), "Body prose after mosaic cover.", fontsize=11)
    d2.save(str(pdf2))
    d2.close()

    rep2 = pdf_to_epub(pdf2, output_path=tmp_path / "c2.epub", language="en")
    assert rep2.audit_after.is_valid is True
    assert rep2.has_cover is True
    assert rep2.cover_source == "rendered_page"
    assert rep2.illustrations_kept == 0

    # Case 3: Pure vector cover (30 drawn shapes, 0 raster images) + explicit cover_render_page
    pdf3 = tmp_path / "cover_vector.pdf"
    d3 = pymupdf.open()
    p0 = d3.new_page(width=595, height=842)
    for i in range(30):
        p0.draw_rect(
            pymupdf.Rect(20 + i * 5, 20 + i * 5, 575 - i * 5, 822 - i * 5), color=(0, 0, 0)
        )
    p0.insert_text((180, 400), "VECTOR TITLE", fontsize=24)
    p1 = d3.new_page(width=595, height=842)
    p1.insert_text((72, 100), "Chapter 1", fontsize=18)
    p1.insert_text((72, 140), "Body prose after vector cover.", fontsize=11)
    d3.save(str(pdf3))
    d3.close()

    rep3 = pdf_to_epub(pdf3, output_path=tmp_path / "c3.epub", language="en")
    assert rep3.audit_after.is_valid is True
    assert rep3.has_cover is True
    assert rep3.cover_source == "rendered_page"

    rep3_explicit = pdf_to_epub(
        pdf3, output_path=tmp_path / "c3_explicit.epub", language="en", cover_render_page=1
    )
    assert rep3_explicit.has_cover is True
    assert rep3_explicit.cover_source == "rendered_page"

    with pytest.raises(ValueError, match="cover_render_page"):
        pdf_to_epub(pdf3, output_path=tmp_path / "bad.epub", cover_render_page=99)
    with pytest.raises(ValueError, match="Cannot specify cover_render_page"):
        pdf_to_epub(pdf3, output_path=tmp_path / "bad2.epub", cover_render_page=1, cover_page=1)


def test_pdf_to_epub_toc_zero_link_fallback_and_vector_heavy_warning(tmp_path: Path) -> None:
    """0-link printed TOC falls back to generated clickable TOC; vector-heavy PDF emits warning."""
    pymupdf = pytest.importorskip("pymupdf")

    # 1. PDF with a printed TOC whose labels don't match real chapters -> falls back to generated
    pdf_toc = tmp_path / "unlinked_toc.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 100), "Índice", fontsize=14)
    p1.insert_text((72, 130), "Módulo Desconocido Alfa .......... 5", fontsize=11)
    p1.insert_text((72, 150), "Módulo Desconocido Beta .......... 15", fontsize=11)
    p1.insert_text((72, 170), "Módulo Desconocido Gamma ......... 25", fontsize=11)
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 100), "Capítulo 1", fontsize=18)
    p2.insert_text((72, 140), "Contenido del capítulo uno.", fontsize=11)
    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((72, 100), "Capítulo 2", fontsize=18)
    p3.insert_text((72, 140), "Contenido del capítulo dos.", fontsize=11)
    doc.save(str(pdf_toc))
    doc.close()

    rep_toc = pdf_to_epub(pdf_toc, output_path=tmp_path / "unlinked_toc.epub", language="es")
    assert rep_toc.audit_after.is_valid is True
    assert rep_toc.toc_page_source == "generated"
    assert rep_toc.inline_toc_entries_linked == 2
    assert rep_toc.toc_page_title == "Índice"
    assert rep_toc.warnings == []

    # 2. Vector-heavy fixed-layout PDF emits clear warning without crashing
    pdf_vec = tmp_path / "fixed_layout_vector.pdf"
    vdoc = pymupdf.open()
    for p_idx in range(3):
        vp = vdoc.new_page(width=595, height=842)
        for j in range(180):
            x = 20 + (j % 15) * 35
            y = 40 + (j // 15) * 55
            vp.draw_rect(pymupdf.Rect(x, y, x + 20, y + 20), color=(0.2, 0.2, 0.2))
        vp.insert_text((72, 100), f"Panel {p_idx + 1}", fontsize=14)
    vdoc.save(str(pdf_vec))
    vdoc.close()

    rep_vec = pdf_to_epub(pdf_vec, output_path=tmp_path / "fixed_layout_vector.epub", language="en")
    assert rep_vec.audit_after.is_valid is True
    assert len(rep_vec.warnings) == 1
    assert "fixed-layout" in rep_vec.warnings[0].lower()


def test_pdf_to_epub_strips_vertical_margin_barcode_noise_and_noleader_toc_pages(
    tmp_path: Path,
) -> None:
    """Rotated DRM/barcode symbol noise and no-leader linked TOC pages are stripped cleanly."""
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "barcode_and_noleader_toc.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Synthetic Course", "author": "Example Author"})

    barcode_noise = "--`,`,````,````````,``,,`,,,-`-`,,`,,`,`,,`-"

    # Page 1: No-leader printed TOC page with internal LINK_GOTO links (like LaTeX hyperref)
    p_toc = doc.new_page(width=595, height=842)
    p_toc.insert_text((72, 100), "Contenido", fontsize=16)
    for row in range(6):
        y = 140 + row * 22
        p_toc.insert_text((72, y), f"Lección {row + 1} Tema sintético   {row + 2}", fontsize=11)

    # Pages 2..7: 6 real chapters with rotated vertical barcode stamp in the side margin
    for ch_idx in range(1, 7):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((565, 500), barcode_noise, fontsize=7, rotate=90)
        pg.insert_text((72, 120), f"Lección {ch_idx} Tema sintético", fontsize=16)
        pg.insert_text(
            (72, 165),
            f"Contenido legítimo del capítulo {ch_idx} con texto narrativo normal.",
            fontsize=11,
        )

    # Attach internal LINK_GOTO links on page 1 pointing to pages 2..7
    p_toc_ref = doc[0]
    for row in range(6):
        y = 130 + row * 22
        p_toc_ref.insert_link(
            {
                "kind": pymupdf.LINK_GOTO,
                "from": pymupdf.Rect(70, y, 500, y + 16),
                "page": row + 1,
            }
        )

    doc.set_toc(
        [
            (1, "Contenido", 1),
            *[(1, f"Lección {i} Tema sintético", i + 1) for i in range(1, 7)],
        ]
    )
    doc.save(str(pdf_path))
    doc.close()

    out_epub = tmp_path / "barcode_and_noleader_toc.epub"
    rep = pdf_to_epub(pdf_path, output_path=out_epub, language="es")
    assert rep.audit_after.is_valid is True
    assert rep.headers_footers_removed >= 6
    assert rep.chapter_count == 6
    assert rep.toc_page_source == "generated"
    assert rep.toc_page_title == "Contenido"

    with zipfile.ZipFile(out_epub, "r") as zf:
        ch_names = sorted(n for n in zf.namelist() if n.startswith("OEBPS/chapter_"))
        assert len(ch_names) == 6
        all_chapters = "\n".join(zf.read(n).decode("utf-8") for n in ch_names)
        assert "````" not in all_chapters
        assert ",,`,," not in all_chapters
        assert "Tema sintético 2" not in all_chapters
        assert "Contenido legítimo del capítulo 1" in all_chapters
        assert "Contenido legítimo del capítulo 6" in all_chapters


def test_pdf_to_epub_interleaves_inline_figures_in_vertical_reading_order(
    tmp_path: Path,
) -> None:
    """Inline figures on mixed text+image pages are embedded right between surrounding text."""
    pymupdf = pytest.importorskip("pymupdf")
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (400, 180), (40, 120, 180)).save(buf, format="PNG")
    fig_bytes = buf.getvalue()

    pdf_path = tmp_path / "inline_figure.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Chapter 1: Diagrams", fontsize=18)
    page.insert_text((72, 150), "In the figure below we can observe the workflow:", fontsize=11)
    # Place figure vertically BETWEEN the two text blocks (~14% page area)
    page.insert_image(pymupdf.Rect(97, 200, 497, 380), stream=fig_bytes)
    page.insert_text(
        (72, 430),
        "After the diagram, the explanation continues seamlessly in the same chapter.",
        fontsize=11,
    )
    doc.save(str(pdf_path))
    doc.close()

    out_epub = tmp_path / "inline_figure.epub"
    rep = pdf_to_epub(pdf_path, output_path=out_epub, language="en")
    assert rep.audit_after.is_valid is True
    assert rep.illustrations_kept == 1
    assert rep.chapter_count == 1

    with zipfile.ZipFile(out_epub, "r") as zf:
        names = set(zf.namelist())
        # Embedded inline inside chapter_001.xhtml rather than pushed to a separate page
        assert "OEBPS/illustration_001.xhtml" not in names
        ch1 = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        pos_before = ch1.index("In the figure below we can observe the workflow:")
        pos_fig = ch1.index('<figure class="inline-figure">')
        pos_after = ch1.index("After the diagram, the explanation continues seamlessly")
        assert pos_before < pos_fig < pos_after


def test_pdf_to_epub_rasterizes_ruled_tables_inline_and_pingu_preserves_orientation(
    tmp_path: Path,
) -> None:
    """Ruled multi-column PDF tables rasterize inline by default and stay unrotated in pingu."""
    pymupdf = pytest.importorskip("pymupdf")
    import io

    from PIL import Image

    from pingu_epubforge.tools.forge import forge_epub

    pdf_path = tmp_path / "ruled_table.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Technical Spec", "author": "Example Author"})
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Chapter 1: Metrics", fontsize=18)
    page.insert_text((72, 140), "Summary paragraph before the specification table.", fontsize=11)

    # Draw a clean 4-row x 3-column ruled table (wide landscape bbox: 450x120)
    col_xs = [72, 222, 372, 522]
    row_ys = [180, 210, 240, 270, 300]
    for y in row_ys:
        page.draw_line((col_xs[0], y), (col_xs[-1], y), color=(0, 0, 0), width=1.0)
    for x in col_xs:
        page.draw_line((x, row_ys[0]), (x, row_ys[-1]), color=(0, 0, 0), width=1.0)

    cells = [
        ["Param", "Min", "Max"],
        ["Alpha", "10", "20"],
        ["Beta", "30", "40"],
        ["Gamma", "50", "60"],
    ]
    for r_idx, row in enumerate(cells):
        for c_idx, val in enumerate(row):
            page.insert_text((col_xs[c_idx] + 8, row_ys[r_idx] + 20), val, fontsize=10)

    page.insert_text((72, 350), "Concluding paragraph after the specification table.", fontsize=11)
    doc.save(str(pdf_path))
    doc.close()

    # 1. Default tables="image" rasterizes the table inline and strips scrambled cell text
    out_img = tmp_path / "ruled_table_img.epub"
    rep_img = pdf_to_epub(pdf_path, output_path=out_img, language="en")
    assert rep_img.audit_after.is_valid is True
    assert rep_img.tables_rasterized == 1
    assert rep_img.illustrations_kept == 1

    with zipfile.ZipFile(out_img, "r") as zf:
        ch1 = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        pos_before = ch1.index("Summary paragraph before the specification table.")
        pos_fig = ch1.index('<figure class="inline-figure">')
        pos_after = ch1.index("Concluding paragraph after the specification table.")
        assert pos_before < pos_fig < pos_after
        assert "<p>Gamma</p>" not in ch1

    # 2. Passing through forge --preset pingu (rotate_landscape="ccw") keeps inline table landscape
    out_pingu = tmp_path / "ruled_table_pingu.epub"
    rep_pingu = forge_epub(out_img, output_path=out_pingu, preset="pingu")
    assert rep_pingu.audit_after.is_valid is True
    with zipfile.ZipFile(out_pingu, "r") as zf:
        tbl_img = next(n for n in zf.namelist() if "illustration_001" in n)
        with Image.open(io.BytesIO(zf.read(tbl_img))) as im:
            assert im.size[0] > im.size[1]  # still wide landscape, never rotated sideways!

    # 3. tables="text" disables rasterization
    out_txt = tmp_path / "ruled_table_txt.epub"
    rep_txt = pdf_to_epub(pdf_path, output_path=out_txt, language="en", tables="text")
    assert rep_txt.tables_rasterized == 0
    assert rep_txt.illustrations_kept == 0


def test_pdf_to_epub_warns_when_many_pages_lack_selectable_text(tmp_path: Path) -> None:
    """Scanned/rasterized PDFs (>=30% image-only pages without text layer) emit a clear warning."""
    pymupdf = pytest.importorskip("pymupdf")
    import io

    from PIL import Image

    pdf_path = tmp_path / "scanned_pages.pdf"
    doc = pymupdf.open()
    for p_idx in range(4):
        pg = doc.new_page(width=595, height=842)
        buf = io.BytesIO()
        Image.new("RGB", (300, 420), (200 - p_idx * 20, 200, 200)).save(buf, format="PNG")
        pg.insert_image(pymupdf.Rect(20, 20, 575, 822), stream=buf.getvalue())
    doc.save(str(pdf_path))
    doc.close()

    rep = pdf_to_epub(pdf_path, output_path=tmp_path / "scanned_pages.epub", language="en")
    assert rep.audit_after.is_valid is True
    assert any("selectable text" in w.lower() for w in rep.warnings)


def test_pdf_to_epub_applies_page_rotation_to_extracted_images(tmp_path: Path) -> None:
    """Images on PDF pages with page.rotation=270 are extracted upright, never double-rotated."""
    pymupdf = pytest.importorskip("pymupdf")
    import io

    from PIL import Image

    from pingu_epubforge.tools.forge import forge_epub

    # Create a landscape unrotated PDF page (842x596) rotated 270 deg CW -> upright 596x842 portrait
    pdf_path = tmp_path / "rotated_scan.pdf"
    doc = pymupdf.open()
    for idx in range(2):
        pg = doc.new_page(width=842, height=596)
        buf = io.BytesIO()
        Image.new("RGB", (800, 560), (40 + idx * 50, 90, 140)).save(buf, format="PNG")
        pg.insert_image(pymupdf.Rect(0, 0, 842, 596), stream=buf.getvalue())
        pg.set_rotation(270)
    doc.save(str(pdf_path))
    doc.close()

    raw_epub = tmp_path / "rotated_scan.epub"
    rep = pdf_to_epub(pdf_path, output_path=raw_epub, language="en")
    assert rep.audit_after.is_valid is True
    assert rep.has_cover is True
    assert rep.illustrations_kept == 1

    # Extracted interior page must already be upright portrait (560x800, h > w)
    with zipfile.ZipFile(raw_epub, "r") as zf:
        im_name = next(n for n in zf.namelist() if n.startswith("OEBPS/images/illustration_001"))
        with Image.open(io.BytesIO(zf.read(im_name))) as im:
            assert im.size[1] > im.size[0]

    # Passing through preset="pingu" keeps upright portrait image untouched (still h > w)
    pingu_epub = tmp_path / "rotated_scan.pingu.epub"
    fp = forge_epub(raw_epub, output_path=pingu_epub, preset="pingu")
    assert fp.audit_after.is_valid is True
    with zipfile.ZipFile(pingu_epub, "r") as zf:
        im_name = next(n for n in zf.namelist() if n.startswith("OEBPS/images/illustration_001"))
        with Image.open(io.BytesIO(zf.read(im_name))) as im:
            assert im.size[1] > im.size[0]
