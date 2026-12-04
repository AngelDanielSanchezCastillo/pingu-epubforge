"""Unit tests for the EPUB structural and Kindle-compatibility auditor."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from conftest import SyntheticChapter
from pingu_epubforge.core.models import Severity
from pingu_epubforge.tools.auditor import audit_epub


def test_audit_valid_epub_passes_cleanly(valid_epub: Path) -> None:
    """A standards-compliant synthetic EPUB reports zero errors and zero warnings."""
    report = audit_epub(valid_epub)

    assert report.is_valid is True
    assert report.errors == []
    assert report.warnings == []
    assert report.title == "Sample Synthetic Book"
    assert report.author == "Example Author"
    assert report.language == "en"
    assert report.media.image_count == 1
    assert report.media.png_count == 1
    assert report.media.images[0].reference_count == 1
    assert report.to_dict()["is_valid"] is True


def test_audit_detects_kindle_issues(epub_with_kindle_issues: Path) -> None:
    """Auditor catches NFD mismatch, non-ASCII, OS junk, missing XML decl, NCX & footnotes."""
    report = audit_epub(epub_with_kindle_issues)

    assert report.is_valid is False
    codes = {issue.code for issue in report.issues}
    assert "UNICODE_NFD_MISMATCH" in codes
    assert "NON_ASCII_FILENAME" in codes
    assert "OS_JUNK_FILE" in codes
    assert "MISSING_XML_UTF8_DECL" in codes
    assert "NCX_MISSING_FILE" in codes
    assert "BROKEN_FOOTNOTE_BACKLINK" in codes


def test_audit_detects_mimetype_violations(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Compressed or missing mimetype entries are reported as critical errors."""
    compressed_mime = epub_builder(tmp_path / "compressed_mime.epub", compress_mimetype=True)
    report1 = audit_epub(compressed_mime)
    assert not report1.is_valid
    assert any(i.code == "MIMETYPE_COMPRESSED" for i in report1.errors)

    no_mime = epub_builder(tmp_path / "no_mime.epub", omit_mimetype=True)
    report2 = audit_epub(no_mime)
    assert not report2.is_valid
    assert any(i.code == "MIMETYPE_MISSING" for i in report2.errors)


def test_audit_detects_broken_img_orphan_and_malformed_xml(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Auditor catches broken image references, orphan files, and malformed XHTML."""
    chapters = [
        SyntheticChapter(
            filename="chapter1.xhtml",
            title="Chapter 1",
            body_html='<p><img src="images/does_not_exist.png" alt="Missing"/></p>',
        ),
        SyntheticChapter(
            filename="broken.xhtml",
            title="Broken XML",
            body_html="<p>Unclosed paragraph<span>text</p>",
        ),
    ]
    epub_path = epub_builder(
        tmp_path / "broken_refs.epub",
        chapters=chapters,
        images=[],
        extra_files={"OEBPS/orphan.txt": b"unlisted file"},
    )

    report = audit_epub(epub_path)
    codes = {issue.code for issue in report.issues}
    assert "BROKEN_IMG_REF" in codes
    assert "XML_MALFORMED" in codes
    assert "ORPHAN_FILE" in codes


def test_audit_groups_repeated_images_by_sha256(epub_with_repeated_images: Path) -> None:
    """Auditor reports duplicate image groups with copy count, references, and dimensions."""
    report = audit_epub(epub_with_repeated_images)

    assert report.is_valid is True
    assert report.media.image_count == 7
    assert len(report.media.duplicate_groups) == 1

    group = report.media.duplicate_groups[0]
    assert group.copy_count == 6
    assert group.total_references == 6
    assert group.width == 60
    assert group.height == 20


def test_audit_invalid_zip_returns_error(tmp_path: Path) -> None:
    """Non-ZIP files yield an INVALID_ZIP error rather than crashing."""
    bad_file = tmp_path / "not_a_zip.epub"
    bad_file.write_bytes(b"plain text, not a zip archive")

    report = audit_epub(bad_file)
    assert not report.is_valid
    assert len(report.errors) == 1
    assert report.errors[0].code == "INVALID_ZIP"
    assert report.errors[0].severity is Severity.ERROR
