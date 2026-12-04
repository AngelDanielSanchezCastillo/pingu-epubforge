"""Unit tests for the EPUB structural and Kindle-compatibility auditor."""

from __future__ import annotations

import zipfile
from collections.abc import Callable
from pathlib import Path

from conftest import SyntheticChapter, SyntheticImage, make_dummy_image_bytes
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


def test_audit_container_opf_spine_and_anchor_edge_cases(tmp_path: Path) -> None:
    """Auditor catches empty zip, misplaced/invalid mimetype, container/OPF/spine & nav errors."""
    # 1. Empty ZIP archive
    empty_zip = tmp_path / "empty.epub"
    with zipfile.ZipFile(empty_zip, "w"):
        pass
    r_empty = audit_epub(empty_zip)
    assert any(i.code == "ARCHIVE_EMPTY" for i in r_empty.errors)

    # 2. Misplaced mimetype with invalid content + missing container.xml
    bad_mime = tmp_path / "bad_mime.epub"
    with zipfile.ZipFile(bad_mime, "w") as zf:
        zf.writestr("OEBPS/readme.txt", b"first")
        zf.writestr("mimetype", b"application/epub+zip\n", compress_type=zipfile.ZIP_STORED)
    r_mime = audit_epub(bad_mime)
    codes_mime = {i.code for i in r_mime.errors}
    assert {"MIMETYPE_NOT_FIRST", "MIMETYPE_INVALID_CONTENT", "CONTAINER_MISSING"} <= codes_mime

    # 3. Malformed container.xml
    bad_container = tmp_path / "bad_container.epub"
    with zipfile.ZipFile(bad_container, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", b"<container><broken")
    assert any(i.code == "CONTAINER_INVALID" for i in audit_epub(bad_container).errors)

    # 4. Missing OPF referenced by container.xml
    missing_opf = tmp_path / "missing_opf.epub"
    with zipfile.ZipFile(missing_opf, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            b'<?xml version="1.0"?>'
            b'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            b'<rootfiles><rootfile full-path="OEBPS/missing.opf"/></rootfiles></container>',
        )
    assert any(i.code == "OPF_MISSING" for i in audit_epub(missing_opf).errors)

    # 5. Missing spine idref, broken SVG <image>, broken link/nav anchors & corrupt image
    broken_struct = tmp_path / "broken_struct.epub"
    with zipfile.ZipFile(broken_struct, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            b'<rootfiles><rootfile full-path="OEBPS/content.opf" '
            b'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            b'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            b"<dc:title>Edge</dc:title></metadata>"
            b"<manifest>"
            b'<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            b'<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            b'<item id="svg1" href="images/icon.svg" media-type="image/svg+xml"/>'
            b'<item id="badimg" href="images/corrupt.jpg" media-type="image/jpeg"/>'
            b"</manifest>"
            b'<spine><itemref idref="ch1"/><itemref idref="ghost_item"/></spine>'
            b"</package>",
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            b'<body><nav epub:type="toc"><ol>'
            b'<li><a href="ch1.xhtml#missing_nav_anchor">Ch1</a></li>'
            b"</ol></nav></body></html>",
        )
        zf.writestr(
            "OEBPS/ch1.xhtml",
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<html xmlns="http://www.w3.org/1999/xhtml" '
            b'xmlns:xlink="http://www.w3.org/1999/xlink">'
            b'<body><p id="p1"><a href="ch1.xhtml#no_such_id">Broken</a></p>'
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<image xlink:href="images/missing_svg.png"/>'
            b'<image xlink:href="images/icon.svg"/></svg></body></html>',
        )
        zf.writestr("OEBPS/images/icon.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>')
        zf.writestr("OEBPS/images/corrupt.jpg", b"not real jpeg bytes")

    r_struct = audit_epub(broken_struct)
    codes_struct = {i.code for i in r_struct.errors}
    assert "SPINE_MISSING_MANIFEST" in codes_struct
    assert "NAV_MISSING_ANCHOR" in codes_struct
    assert "BROKEN_LINK_ANCHOR" in codes_struct
    assert "BROKEN_IMG_REF" in codes_struct
    assert r_struct.media.other_image_count == 1
    assert r_struct.media.jpeg_count == 1


def test_audit_palette_png_transparency_detection(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Auditor detects real transparency in palette-mode (P) PNGs."""
    import io

    from PIL import Image

    img = Image.new("P", (32, 32), color=0)
    img.putpalette([255, 0, 0, 0, 255, 0] + [0] * (256 * 3 - 6))
    buf = io.BytesIO()
    img.save(buf, format="PNG", transparency=0)

    epub_path = epub_builder(
        tmp_path / "palette_png.epub",
        chapters=[
            SyntheticChapter(
                filename="ch1.xhtml",
                title="Ch1",
                body_html='<p><img src="images/pal.png" alt="Pal"/></p>',
            )
        ],
        images=[
            SyntheticImage(filename="images/pal.png", data=buf.getvalue()),
            SyntheticImage(filename="images/opaque.png", data=make_dummy_image_bytes(32, 32)),
        ],
    )
    report = audit_epub(epub_path)
    by_path = {im.path: im for im in report.media.images}
    assert by_path["OEBPS/images/pal.png"].has_transparency is True
    assert by_path["OEBPS/images/opaque.png"].has_transparency is False
