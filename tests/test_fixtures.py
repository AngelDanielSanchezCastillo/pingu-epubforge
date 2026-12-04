"""Verification tests for the synthetic EPUB fixture generators."""

from __future__ import annotations

import io
import unicodedata
import zipfile
from pathlib import Path

from lxml import etree
from PIL import Image


def test_valid_epub_fixture_structure(valid_epub: Path) -> None:
    """The valid_epub fixture produces a spec-compliant EPUB container."""
    assert valid_epub.exists()

    with zipfile.ZipFile(valid_epub, "r") as zf:
        infos = zf.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"

        names = set(zf.namelist())
        assert {
            "META-INF/container.xml",
            "OEBPS/content.opf",
            "OEBPS/toc.ncx",
            "OEBPS/nav.xhtml",
            "OEBPS/styles.css",
            "OEBPS/chapter1.xhtml",
            "OEBPS/chapter2.xhtml",
            "OEBPS/images/sample.png",
        }.issubset(names)

        # Ensure all generated XML/XHTML documents are well-formed.
        for xml_member in (
            "META-INF/container.xml",
            "OEBPS/content.opf",
            "OEBPS/toc.ncx",
            "OEBPS/nav.xhtml",
            "OEBPS/chapter1.xhtml",
            "OEBPS/chapter2.xhtml",
        ):
            etree.fromstring(zf.read(xml_member))

        # Ensure the dummy image is readable by Pillow.
        with Image.open(io.BytesIO(zf.read("OEBPS/images/sample.png"))) as img:
            assert img.size == (120, 80)
            assert img.format == "PNG"


def test_kindle_issues_fixture_contains_expected_defects(epub_with_kindle_issues: Path) -> None:
    """The Kindle issues fixture reliably reproduces NFD, NCX, and junk defects."""
    with zipfile.ZipFile(epub_with_kindle_issues, "r") as zf:
        names = zf.namelist()
        nfd_member = "OEBPS/" + unicodedata.normalize("NFD", "capitulo_año.xhtml")
        nfc_href = unicodedata.normalize("NFC", "capitulo_año.xhtml")

        assert nfd_member in names
        assert "OEBPS/.DS_Store" in names
        assert nfc_href in zf.read("OEBPS/content.opf").decode("utf-8")
        assert not zf.read(nfd_member).startswith(b"<?xml")
        assert "missing_chapter.xhtml#notes_heading" in zf.read("OEBPS/toc.ncx").decode("utf-8")


def test_repeated_images_fixture_contains_duplicate_hashes(
    epub_with_repeated_images: Path,
) -> None:
    """The repeated images fixture emits identical byte payloads across anchored wrappers."""
    with zipfile.ZipFile(epub_with_repeated_images, "r") as zf:
        header_payloads = {zf.read(f"OEBPS/images/header_{i}.png") for i in range(1, 7)}
        assert len(header_payloads) == 1
        assert zf.read("OEBPS/images/illustration.png") not in header_payloads
        assert 'id="page_1"' in zf.read("OEBPS/chapter1.xhtml").decode("utf-8")


def test_large_pngs_fixture_transparency_variants(epub_with_large_pngs: Path) -> None:
    """The large PNGs fixture provides opaque RGBA, transparent RGBA, and RGB PNGs."""
    with zipfile.ZipFile(epub_with_large_pngs, "r") as zf:
        with Image.open(io.BytesIO(zf.read("OEBPS/images/opaque_rgba.png"))) as opaque:
            assert opaque.mode == "RGBA"
            alpha_extrema = opaque.getchannel("A").getextrema()
            assert alpha_extrema == (255, 255)

        with Image.open(io.BytesIO(zf.read("OEBPS/images/transparent_rgba.png"))) as trans:
            assert trans.mode == "RGBA"
            alpha_extrema = trans.getchannel("A").getextrema()
            assert alpha_extrema == (0, 255)

        with Image.open(io.BytesIO(zf.read("OEBPS/images/rgb_photo.png"))) as rgb:
            assert rgb.mode == "RGB"
