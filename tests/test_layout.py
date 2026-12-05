"""Synthetic tests for CSS layout normalization and EPUB 2/3 strict schema checks."""

from __future__ import annotations

import zipfile
from pathlib import Path

from typer.testing import CliRunner

from conftest import (
    SyntheticChapter,
    SyntheticImage,
    build_synthetic_epub,
    make_dummy_image_bytes,
)
from pingu_epubforge.cli import app
from pingu_epubforge.core.layout_utils import normalize_css_layout
from pingu_epubforge.tools.auditor import audit_epub
from pingu_epubforge.tools.forge import forge_epub
from pingu_epubforge.tools.kindle_fixer import fix_epub
from pingu_epubforge.tools.pdf_converter import pdf_to_epub

runner = CliRunner()

_SAMPLE_CALIBRE_CSS = """\
@page { margin: 5pt; }
/* Simulated Word/Calibre export stylesheet */
.wrapper_tbl {
  display: table;
  line-height: 1.2;
  margin: 0;
  padding: 0 0 0 36pt;
}
.dialogue_row {
  display: table-row;
  line-height: 2;
  margin: 0;
  padding: 0;
}
.bullet_cell {
  display: table-cell;
  font-weight: bold;
}
.text_cell {
  display: table-cell;
}
.indented_block {
  display: block;
  line-height: 2.0;
  margin: 0 0 6pt 36pt;
}
.body_para {
  line-height: 1.4;
  margin: 0 0 6pt 0;
}
blockquote {
  margin-left: 36pt;
  line-height: 2;
}
table {
  display: table;
  padding-left: 36pt;
}
"""


def test_normalize_css_layout_unwraps_calibre_table_dialogues_and_preserves_semantic_tags() -> None:
    """CSS-table dialogues, 36pt indents, and line-height 2 are normalized safely."""
    updated, count = normalize_css_layout(_SAMPLE_CALIBRE_CSS)
    assert count == 5

    # CSS-table dialogue classes converted to reflowable block/inline layout
    assert ".wrapper_tbl" in updated
    assert "padding: 0 0 0 0;" in updated
    assert ".dialogue_row" in updated
    assert "text-indent: 1.2em;" in updated
    assert "line-height: 1.45;" in updated
    assert "display: inline;" in updated
    assert "margin: 0 0 6pt 0;" in updated

    # Normal body rule remains untouched
    assert "line-height: 1.4;" in updated

    # Protected semantic tags (blockquote, table, @page) stay untouched
    assert "blockquote {\n  margin-left: 36pt;\n  line-height: 2;\n}" in updated
    assert "table {\n  display: table;\n  padding-left: 36pt;\n}" in updated
    assert "@page { margin: 5pt; }" in updated


def test_fix_and_forge_normalize_layout_end_to_end(tmp_path: Path) -> None:
    """fix_epub and forge_epub normalize stylesheet layout while preserving valid EPUB."""
    epub = build_synthetic_epub(
        tmp_path / "calibre_indented.epub",
        chapters=[
            SyntheticChapter(
                filename="chapter1.xhtml",
                title="Chapter 1",
                body_html=(
                    "<h1>Chapter 1</h1>\n"
                    '<div class="wrapper_tbl"><div class="dialogue_row">'
                    '<span class="bullet_cell">- </span>'
                    '<span class="text_cell">Lorem ipsum dialogue line.</span>'
                    "</div></div>\n"
                    '<p class="indented_block">Ut enim ad minim veniam.</p>'
                ),
            )
        ],
        images=[],
    )
    # Replace styles.css with our synthetic Calibre-like stylesheet
    with zipfile.ZipFile(epub, "r") as zin:
        entries = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(epub, "w") as zout:
        for info, raw in entries:
            payload = _SAMPLE_CALIBRE_CSS.encode("utf-8") if info.filename.endswith(".css") else raw
            zout.writestr(info, payload)

    fixed_path = tmp_path / "fixed_layout.epub"
    report = fix_epub(epub, output_path=fixed_path, normalize_layout=True)
    assert report.audit_after.is_valid
    assert any(a.kind == "normalize_layout" for a in report.actions)

    with zipfile.ZipFile(fixed_path) as zf:
        css_after = zf.read("OEBPS/styles.css").decode("utf-8")
        xhtml_after = zf.read("OEBPS/chapter1.xhtml").decode("utf-8")
    assert "display: table-row" not in css_after
    assert "display: table-cell" not in css_after
    assert "36pt" not in css_after.split("blockquote")[0]
    assert "Lorem ipsum dialogue line." in xhtml_after

    forged_path = tmp_path / "forged_layout.epub"
    forge_report = forge_epub(epub, output_path=forged_path, normalize_layout=True)
    assert forge_report.audit_after.is_valid

    cli_out = tmp_path / "cli_layout.epub"
    res = runner.invoke(app, ["fix", str(epub), "-o", str(cli_out), "--normalize-layout"])
    assert res.exit_code == 0, res.output
    assert cli_out.is_file()


def test_auditor_and_fixer_enforce_epub2_and_epub3_schema_rules(tmp_path: Path) -> None:
    """Auditor flags hybrid EPUB 2/3 defects and fix_epub repairs them cleanly."""
    # 1. EPUB 2.0 archive with illegal EPUB 3 `properties` attribute
    epub2_bad = build_synthetic_epub(tmp_path / "epub2_bad.epub", epub_version="2.0")
    with zipfile.ZipFile(epub2_bad, "r") as zin:
        entries = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(epub2_bad, "w") as zout:
        for info, raw in entries:
            if info.filename.endswith(".opf"):
                raw = raw.replace(
                    b'id="ch1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>',
                    b'id="ch1" href="chapter1.xhtml" '
                    b'media-type="application/xhtml+xml" properties="svg"/>',
                )
            zout.writestr(info, raw)

    audit_bad2 = audit_epub(epub2_bad)
    assert not audit_bad2.is_valid
    assert any(i.code == "EPUB2_INVALID_PROPERTIES" for i in audit_bad2.errors)

    epub2_fixed = tmp_path / "epub2_fixed.epub"
    fix_report2 = fix_epub(epub2_bad, output_path=epub2_fixed)
    assert fix_report2.audit_after.is_valid
    assert not fix_report2.audit_after.errors
    assert not fix_report2.audit_after.warnings

    # 2. EPUB 2.0 archive with cover must NOT receive EPUB 3 properties="cover-image"
    epub2_cov = build_synthetic_epub(
        tmp_path / "epub2_cover.epub",
        epub_version="2.0",
        chapters=[
            SyntheticChapter(
                filename="chapter1.xhtml",
                title="Chapter 1",
                body_html="<h1>Chapter 1</h1><p>Lorem ipsum.</p>",
            )
        ],
        images=[
            SyntheticImage(
                filename="images/cover.png",
                data=make_dummy_image_bytes(300, 450, (80, 120, 160), fmt="PNG"),
                media_type="image/png",
            )
        ],
    )
    epub2_cov_fixed = tmp_path / "epub2_cover_fixed.epub"
    rep_cov = fix_epub(epub2_cov, output_path=epub2_cov_fixed)
    assert rep_cov.audit_after.is_valid
    with zipfile.ZipFile(epub2_cov_fixed) as zf:
        opf2 = zf.read("OEBPS/content.opf").decode("utf-8")
    assert 'name="cover"' in opf2
    assert 'properties="cover-image"' not in opf2

    # 3. EPUB 3.0 archive missing dcterms:modified and missing properties="svg"
    epub3_bad = build_synthetic_epub(
        tmp_path / "epub3_bad.epub",
        epub_version="3.0",
        chapters=[
            SyntheticChapter(
                filename="art.xhtml",
                title="Art",
                body_html=(
                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
                    '<rect width="100" height="100"/></svg>'
                ),
            )
        ],
        images=[],
    )
    with zipfile.ZipFile(epub3_bad, "r") as zin:
        entries = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(epub3_bad, "w") as zout:
        for info, raw in entries:
            if info.filename.endswith(".opf"):
                raw = raw.replace(
                    b'    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>\n',
                    b"",
                ).replace(b' properties="svg"', b"")
            zout.writestr(info, raw)

    audit_bad3 = audit_epub(epub3_bad)
    warn_codes = {i.code for i in audit_bad3.warnings}
    assert "EPUB3_MISSING_MODIFIED" in warn_codes
    assert "EPUB3_MISSING_SVG_PROPERTY" in warn_codes

    epub3_fixed = tmp_path / "epub3_fixed.epub"
    fix_report3 = fix_epub(epub3_bad, output_path=epub3_fixed)
    assert fix_report3.audit_after.is_valid
    assert not fix_report3.audit_after.warnings


def test_pdf2epub_emits_strict_epub3_schema(synthetic_novel_pdf: Path, tmp_path: Path) -> None:
    """pdf_to_epub outputs strict EPUB 3.0 with dcterms:modified and SVG properties."""
    out_epub = tmp_path / "strict_epub3.epub"
    report = pdf_to_epub(synthetic_novel_pdf, output_path=out_epub, language="es")

    assert report.audit_after.is_valid
    assert not report.audit_after.errors
    assert not report.audit_after.warnings

    with zipfile.ZipFile(out_epub) as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        ch1 = zf.read("OEBPS/chapter_001.xhtml").decode("utf-8")
        import io

        from PIL import Image

        illus_raw = zf.read("OEBPS/images/illustration_001.jpg")
        im = Image.open(io.BytesIO(illus_raw))
        assert not im.info.get("progressive")
    assert 'version="3.0"' in opf
    assert 'property="dcterms:modified"' in opf
    assert 'properties="svg"' in opf
    assert "<!DOCTYPE html>" in ch1
    assert 'xml:lang="es"' in ch1


def test_creator_email_warning_and_pdf_author_sanitization(tmp_path: Path) -> None:
    """Auditor warns on raw email <dc:creator> and pdf2epub sanitizes PDF email authors."""
    import pytest

    epub = build_synthetic_epub(tmp_path / "email_creator.epub", author="user@example.com")
    report = audit_epub(epub)
    assert any(i.code == "CREATOR_EMAIL_ADDRESS" for i in report.warnings)

    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "email_author.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Synthetic Book", "author": "someone@example.com"})
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 110), "Chapter 1", fontsize=18)
    page.insert_text((72, 160), "Lorem ipsum dolor sit amet.", fontsize=11)
    doc.save(str(pdf_path))
    doc.close()

    out_epub = tmp_path / "sanitized.epub"
    conv = pdf_to_epub(pdf_path, output_path=out_epub)
    assert conv.author == "Unknown Author"
    assert conv.audit_after.is_valid
    assert not conv.audit_after.warnings
