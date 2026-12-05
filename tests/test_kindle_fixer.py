"""Unit tests for the Kindle structural repair tool."""

from __future__ import annotations

import unicodedata
import zipfile
from collections.abc import Callable
from pathlib import Path

from conftest import SyntheticChapter, SyntheticImage, make_dummy_image_bytes
from pingu_epubforge.tools.kindle_fixer import fix_epub


def test_fix_epub_repairs_all_kindle_issues_non_destructively(
    epub_with_kindle_issues: Path,
) -> None:
    """fix_epub resolves NFD/non-ASCII, NCX, back-links, XML decls, OS junk, and TOC dots."""
    original_bytes = epub_with_kindle_issues.read_bytes()

    report = fix_epub(epub_with_kindle_issues, clean_toc=True)

    # Non-destructive default writes <stem>.fixed.epub and leaves source untouched.
    out_path = Path(report.output_path)
    assert out_path != epub_with_kindle_issues
    assert out_path.name == "kindle_issues_sample.fixed.epub"
    assert out_path.is_file()
    assert epub_with_kindle_issues.read_bytes() == original_bytes

    assert not report.audit_before.is_valid
    assert report.audit_after.is_valid is True
    assert report.audit_after.errors == []
    assert report.audit_after.warnings == []

    action_kinds = {action.kind for action in report.actions}
    assert {
        "remove_os_junk",
        "rename_ascii",
        "add_xml_decl",
        "fix_ncx_target",
        "fix_internal_link",
        "clean_toc_label",
    }.issubset(action_kinds)

    with zipfile.ZipFile(out_path, "r") as zf:
        names = zf.namelist()
        assert "OEBPS/capitulo_ano.xhtml" in names
        assert "OEBPS/.DS_Store" not in names
        assert all(name.isascii() for name in names)

        ncx_text = zf.read("OEBPS/toc.ncx").decode("utf-8")
        assert "notes.xhtml#notes_heading" in ncx_text
        assert "missing_chapter.xhtml" not in ncx_text
        assert "<text>Chapter 1</text>" in ncx_text
        assert "<text>Notes</text>" in ncx_text
        assert "........" not in ncx_text

        notes_text = zf.read("OEBPS/notes.xhtml").decode("utf-8")
        assert 'href="capitulo_ano.xhtml#back_note_1"' in notes_text
        assert "wrong_chapter.xhtml" not in notes_text


def test_fix_epub_updates_css_url_references_on_ascii_rename(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Renaming a non-ASCII image updates references in CSS url(...) and XHTML."""
    nfd_img = unicodedata.normalize("NFD", "images/ilustración.png")
    img_bytes = make_dummy_image_bytes(64, 64, (80, 120, 160))
    chapters = [
        SyntheticChapter(
            filename="chapter1.xhtml",
            title="Chapter 1",
            body_html=(
                "<h1>Chapter 1</h1>\n"
                f'<p><img src="{unicodedata.normalize("NFC", "images/ilustración.png")}" '
                'alt="Decor"/></p>'
            ),
        )
    ]
    epub_path = epub_builder(
        tmp_path / "css_non_ascii.epub",
        chapters=chapters,
        images=[SyntheticImage(filename=nfd_img, data=img_bytes)],
        extra_files={},
    )
    # Inject CSS referencing the non-ASCII image.
    with zipfile.ZipFile(epub_path, "a") as zf:
        zf.writestr(
            "OEBPS/extra.css",
            'body { background-image: url("images/ilustración.png"); }\n'.encode(),
        )

    out_path = tmp_path / "fixed_css.epub"
    report = fix_epub(epub_path, output_path=out_path)

    with zipfile.ZipFile(out_path, "r") as zf:
        assert "OEBPS/images/ilustracion.png" in zf.namelist()
        css_text = zf.read("OEBPS/extra.css").decode("utf-8")
        assert "images/ilustracion.png" in css_text
        ch1_text = zf.read("OEBPS/chapter1.xhtml").decode("utf-8")
        assert "images/ilustracion.png" in ch1_text

    assert any(a.kind == "rename_ascii" for a in report.actions)


def test_fix_epub_in_place_overwrites_source(epub_with_kindle_issues: Path) -> None:
    """in_place=True atomically updates the input file and passes post-audit."""
    report = fix_epub(epub_with_kindle_issues, in_place=True, clean_toc=True)

    assert Path(report.output_path) == epub_with_kindle_issues
    assert report.audit_after.is_valid is True
    assert report.audit_after.warnings == []


def test_fix_epub_repairs_malformed_html4_unclosed_img_and_custom_uri_schemes(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """fix_epub converts unclosed HTML4 tags to valid XHTML and ignores custom URI schemes."""
    img_bytes = make_dummy_image_bytes(60, 60, (90, 110, 130))
    chapters = [
        SyntheticChapter(
            filename="ch1.xhtml",
            title="Chapter 1",
            body_html=(
                "<h1>Chapter 1</h1>\n"
                '<div class="pic"><img src="images/pic.png" alt="Pic"></div>\n'
                '<p>External custom scheme <a href="customapp:profile/12345">Link</a>.</p>'
            ),
        )
    ]
    epub_path = epub_builder(
        tmp_path / "malformed_html4.epub",
        chapters=chapters,
        images=[SyntheticImage(filename="images/pic.png", data=img_bytes)],
    )
    report = fix_epub(epub_path, output_path=tmp_path / "repaired_html4.epub")

    assert any(i.code == "XML_MALFORMED" for i in report.audit_before.errors)
    assert any(a.kind == "repair_malformed_xhtml" for a in report.actions)
    assert report.audit_after.is_valid is True
    assert report.audit_after.errors == []
