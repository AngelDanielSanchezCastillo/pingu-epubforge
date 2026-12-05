"""Synthetic EPUB and image fixture generators for automated tests.

All test fixtures are generated 100% programmatically in temporary directories
using generic placeholder text and Pillow-generated images. No real books or
copyrighted assets are ever stored in this repository.
"""

from __future__ import annotations

import io
import unicodedata
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from PIL import Image

EPUB_MIMETYPE_BYTES = b"application/epub+zip"


@dataclass(frozen=True)
class SyntheticChapter:
    """Definition of a synthetic XHTML chapter inside a test EPUB."""

    filename: str
    title: str
    body_html: str
    xml_declaration: bool = True
    ncx_src: str | None = None
    ncx_label: str | None = None
    zip_filename: str | None = None
    in_spine: bool = True


@dataclass(frozen=True)
class SyntheticImage:
    """Definition of a synthetic image asset inside a test EPUB."""

    filename: str
    data: bytes
    media_type: str = "image/png"
    in_manifest: bool = True


def make_dummy_image_bytes(
    width: int = 120,
    height: int = 80,
    color: tuple[int, ...] = (64, 128, 192),
    *,
    fmt: str = "PNG",
    mode: str = "RGB",
    transparent_corner: bool = False,
) -> bytes:
    """Generate a synthetic image in memory using Pillow.

    Args:
        width: Image width in pixels.
        height: Image height in pixels.
        color: Base pixel color matching ``mode``.
        fmt: Pillow output format (for example ``"PNG"`` or ``"JPEG"``).
        mode: Pillow image mode (for example ``"RGB"`` or ``"RGBA"``).
        transparent_corner: When ``True`` and ``mode == "RGBA"``, sets a
            transparent corner region so transparency checks can detect real alpha.

    Returns:
        Encoded image bytes.
    """
    if mode == "RGBA" and len(color) == 3:
        fill_color: tuple[int, ...] = (color[0], color[1], color[2], 255)
    else:
        fill_color = color

    image = Image.new(mode, (width, height), color=fill_color)

    # Draw a deterministic synthetic pattern so compression behaves realistically.
    pixels = image.load()
    if pixels is not None:
        for y in range(0, height, max(1, height // 8)):
            for x in range(0, width, max(1, width // 8)):
                if mode == "RGBA":
                    pixels[x, y] = ((x * 7) % 255, (y * 11) % 255, 180, 255)
                else:
                    pixels[x, y] = ((x * 7) % 255, (y * 11) % 255, 180)
        if mode == "RGBA" and transparent_corner:
            for y in range(min(10, height)):
                for x in range(min(10, width)):
                    pixels[x, y] = (0, 0, 0, 0)

    buffer = io.BytesIO()
    save_kwargs: dict[str, object] = {}
    if fmt.upper() == "JPEG":
        save_kwargs["quality"] = 85
    image.save(buffer, format=fmt, **save_kwargs)
    return buffer.getvalue()


def _render_xhtml(
    title: str,
    body_html: str,
    *,
    xml_declaration: bool = True,
    epub_version: str = "3.0",
) -> bytes:
    """Render a minimal valid XHTML document (HTML5 for EPUB 3, XHTML 1.1 for EPUB 2)."""
    header = '<?xml version="1.0" encoding="utf-8"?>\n' if xml_declaration else ""
    doctype = (
        "<!DOCTYPE html>\n"
        if epub_version.startswith("3")
        else (
            '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
            '"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n'
        )
    )
    doc = (
        f"{header}"
        f"{doctype}"
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en">\n'
        "<head>\n"
        f"  <title>{escape(title)}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles.css"/>\n'
        "</head>\n"
        "<body>\n"
        f"{body_html}\n"
        "</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def _render_container_xml(opf_path: str = "OEBPS/content.opf") -> bytes:
    """Render META-INF/container.xml."""
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        f'    <rootfile full-path="{escape(opf_path)}" '
        'media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )
    return xml.encode("utf-8")


def _render_content_opf(
    title: str,
    author: str,
    book_id: str,
    language: str,
    chapters: Sequence[SyntheticChapter],
    images: Sequence[SyntheticImage],
    *,
    epub_version: str = "3.0",
) -> bytes:
    """Render OEBPS/content.opf with manifest and spine."""
    is_epub3 = epub_version.startswith("3")
    manifest_lines = [
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
    ]
    if is_epub3:
        manifest_lines.append(
            '    <item id="nav" href="nav.xhtml" '
            'media-type="application/xhtml+xml" properties="nav"/>'
        )
    manifest_lines.append('    <item id="css" href="styles.css" media-type="text/css"/>')
    spine_lines: list[str] = []

    for idx, chapter in enumerate(chapters, start=1):
        item_id = f"ch{idx}"
        svg_prop = ' properties="svg"' if (is_epub3 and "<svg" in chapter.body_html.lower()) else ""
        manifest_lines.append(
            f'    <item id="{item_id}" href="{escape(chapter.filename)}" '
            f'media-type="application/xhtml+xml"{svg_prop}/>'
        )
        if chapter.in_spine:
            spine_lines.append(f'    <itemref idref="{item_id}"/>')

    for idx, img in enumerate(images, start=1):
        if img.in_manifest:
            manifest_lines.append(
                f'    <item id="img{idx}" href="{escape(img.filename)}" '
                f'media-type="{escape(img.media_type)}"/>'
            )

    modified_line = (
        '    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>\n' if is_epub3 else ""
    )
    manifest_xml = "\n".join(manifest_lines)
    spine_xml = "\n".join(spine_lines)
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<package xmlns="http://www.idpf.org/2007/opf" version="{escape(epub_version)}" '
        'unique-identifier="BookId">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:opf="http://www.idpf.org/2007/opf">\n'
        f"    <dc:title>{escape(title)}</dc:title>\n"
        f"    <dc:creator>{escape(author)}</dc:creator>\n"
        f"    <dc:language>{escape(language)}</dc:language>\n"
        f'    <dc:identifier id="BookId">{escape(book_id)}</dc:identifier>\n'
        f"{modified_line}"
        "  </metadata>\n"
        "  <manifest>\n"
        f"{manifest_xml}\n"
        "  </manifest>\n"
        '  <spine toc="ncx">\n'
        f"{spine_xml}\n"
        "  </spine>\n"
        "</package>\n"
    )
    return xml.encode("utf-8")


def _render_toc_ncx(
    title: str,
    book_id: str,
    chapters: Sequence[SyntheticChapter],
) -> bytes:
    """Render OEBPS/toc.ncx navigation map."""
    nav_points: list[str] = []
    for idx, chapter in enumerate(chapters, start=1):
        label = chapter.ncx_label if chapter.ncx_label is not None else chapter.title
        src = chapter.ncx_src if chapter.ncx_src is not None else chapter.filename
        nav_points.append(
            f'    <navPoint id="navPoint-{idx}" playOrder="{idx}">\n'
            f"      <navLabel><text>{escape(label)}</text></navLabel>\n"
            f'      <content src="{escape(src)}"/>\n'
            "    </navPoint>"
        )

    nav_map = "\n".join(nav_points)
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="{escape(book_id)}"/>\n'
        '    <meta name="dtb:depth" content="1"/>\n'
        '    <meta name="dtb:totalPageCount" content="0"/>\n'
        '    <meta name="dtb:maxPageNumber" content="0"/>\n'
        "  </head>\n"
        f"  <docTitle><text>{escape(title)}</text></docTitle>\n"
        "  <navMap>\n"
        f"{nav_map}\n"
        "  </navMap>\n"
        "</ncx>\n"
    )
    return xml.encode("utf-8")


def _render_nav_xhtml(title: str, chapters: Sequence[SyntheticChapter]) -> bytes:
    """Render an EPUB 3 compatible OEBPS/nav.xhtml."""
    items = "\n".join(
        f'        <li><a href="{escape(ch.filename)}">{escape(ch.title)}</a></li>'
        for ch in chapters
    )
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">\n'
        "<head>\n"
        f"  <title>{escape(title)}</title>\n"
        "</head>\n"
        "<body>\n"
        '  <nav epub:type="toc" id="toc">\n'
        "    <h1>Table of Contents</h1>\n"
        "    <ol>\n"
        f"{items}\n"
        "    </ol>\n"
        "  </nav>\n"
        "</body>\n"
        "</html>\n"
    )
    return xml.encode("utf-8")


def build_synthetic_epub(
    output_path: Path,
    *,
    title: str = "Sample Synthetic Book",
    author: str = "Example Author",
    book_id: str = "urn:uuid:00000000-0000-4000-8000-000000000001",
    language: str = "en",
    chapters: Sequence[SyntheticChapter] | None = None,
    images: Sequence[SyntheticImage] | None = None,
    extra_files: dict[str, bytes] | None = None,
    compress_mimetype: bool = False,
    omit_mimetype: bool = False,
    epub_version: str = "3.0",
) -> Path:
    """Create a synthetic EPUB archive on disk for automated testing.

    Args:
        output_path: Destination path (inside ``tmp_path``) for the EPUB file.
        title: Book title metadata.
        author: Book author metadata.
        book_id: Unique identifier for OPF and NCX.
        language: BCP 47 language code.
        chapters: Sequence of synthetic chapters; defaults to two Lorem ipsum chapters.
        images: Sequence of synthetic images; defaults to one dummy PNG illustration.
        extra_files: Optional mapping of raw ZIP member paths to bytes (for example
            ``.DS_Store`` or orphan files).
        compress_mimetype: If ``True``, intentionally deflate ``mimetype`` to simulate
            a spec violation.
        omit_mimetype: If ``True``, omit the ``mimetype`` entry completely.

    Returns:
        The path to the written synthetic EPUB file.
    """
    resolved_chapters: Sequence[SyntheticChapter] = (
        chapters
        if chapters is not None
        else (
            SyntheticChapter(
                filename="chapter1.xhtml",
                title="Chapter 1",
                body_html=(
                    '<h1 id="ch1">Chapter 1</h1>\n'
                    "<p>Lorem ipsum dolor sit amet, consectetur adipiscing elit.</p>\n"
                    '<p><img src="images/sample.png" alt="Synthetic sample illustration"/></p>'
                ),
            ),
            SyntheticChapter(
                filename="chapter2.xhtml",
                title="Chapter 2",
                body_html=(
                    '<h1 id="ch2">Chapter 2</h1>\n'
                    "<p>Sed do eiusmod tempor incididunt ut labore et dolore magna aliqua.</p>"
                ),
            ),
        )
    )
    resolved_images: Sequence[SyntheticImage] = (
        images
        if images is not None
        else (
            SyntheticImage(
                filename="images/sample.png",
                data=make_dummy_image_bytes(120, 80, (40, 110, 180), fmt="PNG", mode="RGB"),
                media_type="image/png",
            ),
        )
    )

    css_bytes = b"body { font-family: serif; line-height: 1.5; }\nimg { max-width: 100%; }\n"

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w") as zf:
        if not omit_mimetype:
            mime_compress = zipfile.ZIP_DEFLATED if compress_mimetype else zipfile.ZIP_STORED
            zf.writestr("mimetype", EPUB_MIMETYPE_BYTES, compress_type=mime_compress)

        zf.writestr(
            "META-INF/container.xml",
            _render_container_xml(),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/content.opf",
            _render_content_opf(
                title=title,
                author=author,
                book_id=book_id,
                language=language,
                chapters=resolved_chapters,
                images=resolved_images,
                epub_version=epub_version,
            ),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/toc.ncx",
            _render_toc_ncx(title=title, book_id=book_id, chapters=resolved_chapters),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        if epub_version.startswith("3"):
            zf.writestr(
                "OEBPS/nav.xhtml",
                _render_nav_xhtml(title=title, chapters=resolved_chapters),
                compress_type=zipfile.ZIP_DEFLATED,
            )
        zf.writestr("OEBPS/styles.css", css_bytes, compress_type=zipfile.ZIP_DEFLATED)

        for chapter in resolved_chapters:
            member_name = chapter.zip_filename or chapter.filename
            zf.writestr(
                f"OEBPS/{member_name}",
                _render_xhtml(
                    chapter.title,
                    chapter.body_html,
                    xml_declaration=chapter.xml_declaration,
                    epub_version=epub_version,
                ),
                compress_type=zipfile.ZIP_DEFLATED,
            )

        for img in resolved_images:
            zf.writestr(
                f"OEBPS/{img.filename}",
                img.data,
                compress_type=zipfile.ZIP_DEFLATED,
            )

        if extra_files:
            for member_path, raw_bytes in extra_files.items():
                zf.writestr(member_path, raw_bytes, compress_type=zipfile.ZIP_DEFLATED)

    return output_path


@pytest.fixture
def epub_builder() -> Callable[..., Path]:
    """Return the synthetic EPUB builder factory for customized test scenarios."""
    return build_synthetic_epub


@pytest.fixture
def valid_epub(tmp_path: Path) -> Path:
    """Build a clean, standards-compliant synthetic EPUB fixture."""
    return build_synthetic_epub(tmp_path / "valid_sample.epub")


@pytest.fixture
def epub_with_kindle_issues(tmp_path: Path) -> Path:
    """Build a synthetic EPUB exhibiting common Send to Kindle compatibility defects.

    Includes:
    - An NFC OPF filename stored as NFD in the ZIP archive (macOS APFS mismatch)
    - Missing UTF-8 XML declaration in an XHTML chapter
    - A broken ``toc.ncx`` target pointing to a non-existent file while its anchor
      exists uniquely in another chapter
    - A misaligned footnote back-link pointing to the wrong chapter
    - Printed-PDF dot leaders and page numbers in TOC labels
    - An OS junk ``.DS_Store`` entry
    """
    nfc_name = unicodedata.normalize("NFC", "capitulo_año.xhtml")
    nfd_name = unicodedata.normalize("NFD", "capitulo_año.xhtml")

    chapters = [
        SyntheticChapter(
            filename=nfc_name,
            zip_filename=nfd_name,
            title="Chapter 1",
            ncx_label="Chapter 1 ................. 12",
            xml_declaration=False,
            body_html=(
                '<h1 id="ch1_start">Chapter 1</h1>\n'
                '<p>Lorem ipsum dolor sit amet <a id="back_note_1" href="notes.xhtml#note_1">[1]'
                "</a>.</p>"
            ),
        ),
        SyntheticChapter(
            filename="notes.xhtml",
            title="Notes",
            ncx_src="missing_chapter.xhtml#notes_heading",
            ncx_label="Notes ..................... 48",
            body_html=(
                '<h1 id="notes_heading">Notes</h1>\n'
                '<p id="note_1">Synthetic note text '
                '<a href="wrong_chapter.xhtml#back_note_1">Back</a>.</p>'
            ),
        ),
    ]
    return build_synthetic_epub(
        tmp_path / "kindle_issues_sample.epub",
        chapters=chapters,
        images=[],
        extra_files={"OEBPS/.DS_Store": b"\x00\x00\x00\x01Bud1"},
    )


@pytest.fixture
def epub_with_repeated_images(tmp_path: Path) -> Path:
    """Build a synthetic EPUB with repeated decorative images wrapped in anchored tags.

    Simulates PDF-to-EPUB exports that emit duplicate image files on every page,
    wrapped inside ``<p id="page_N"><img .../></p>`` referenced by ``toc.ncx``.
    """
    repeated_bytes = make_dummy_image_bytes(60, 20, (200, 180, 160), fmt="PNG", mode="RGB")
    unique_illustration = make_dummy_image_bytes(400, 600, (30, 60, 90), fmt="PNG", mode="RGB")

    images: list[SyntheticImage] = [
        SyntheticImage(filename=f"images/header_{idx}.png", data=repeated_bytes)
        for idx in range(1, 7)
    ]
    images.append(SyntheticImage(filename="images/illustration.png", data=unique_illustration))

    chapters = [
        SyntheticChapter(
            filename=f"chapter{idx}.xhtml",
            title=f"Chapter {idx}",
            ncx_src=f"chapter{idx}.xhtml#page_{idx}",
            body_html=(
                f'<p id="page_{idx}"><img src="images/header_{idx}.png" alt="Header"/></p>\n'
                f"<h1>Chapter {idx}</h1>\n"
                "<p>Lorem ipsum dolor sit amet, consectetur adipiscing elit.</p>"
                + (
                    '\n<p><img src="images/illustration.png" alt="Full illustration"/></p>'
                    if idx == 1
                    else ""
                )
            ),
        )
        for idx in range(1, 7)
    ]

    return build_synthetic_epub(
        tmp_path / "repeated_images_sample.epub",
        chapters=chapters,
        images=images,
    )


@pytest.fixture
def epub_with_large_pngs(tmp_path: Path) -> Path:
    """Build a synthetic EPUB containing opaque RGBA, transparent RGBA, and RGB PNGs."""
    opaque_rgba = make_dummy_image_bytes(320, 240, (90, 130, 170, 255), fmt="PNG", mode="RGBA")
    transparent_rgba = make_dummy_image_bytes(
        200,
        200,
        (170, 90, 130, 255),
        fmt="PNG",
        mode="RGBA",
        transparent_corner=True,
    )
    rgb_png = make_dummy_image_bytes(320, 240, (50, 150, 100), fmt="PNG", mode="RGB")

    images = [
        SyntheticImage(filename="images/opaque_rgba.png", data=opaque_rgba),
        SyntheticImage(filename="images/transparent_rgba.png", data=transparent_rgba),
        SyntheticImage(filename="images/rgb_photo.png", data=rgb_png),
    ]
    chapters = [
        SyntheticChapter(
            filename="gallery.xhtml",
            title="Synthetic Gallery",
            body_html=(
                "<h1>Synthetic Gallery</h1>\n"
                '<p><img src="images/opaque_rgba.png" alt="Opaque RGBA"/></p>\n'
                '<p><img src="images/transparent_rgba.png" alt="Transparent RGBA"/></p>\n'
                '<p><img src="images/rgb_photo.png" alt="RGB PNG"/></p>'
            ),
        )
    ]
    return build_synthetic_epub(
        tmp_path / "large_pngs_sample.epub",
        chapters=chapters,
        images=images,
    )


@pytest.fixture
def synthetic_novel_pdf(tmp_path: Path) -> Path:
    """Build a 100% synthetic multi-page typeset novel PDF in ``tmp_path`` using PyMuPDF.

    Includes:
    - Running top header and bottom page numbers inside margin crop zones
    - A repeated small margin logo across 4 pages (must be discarded)
    - A tiny decorative icon on page 1 (must be discarded)
    - A full-page Pillow-generated illustration on page 3 (must be kept on a dedicated page)
    - Hard-wrapped paragraphs with hyphenation and two chapters (``Chapter 1`` and ``Chapter 2``)
    """
    pymupdf = pytest.importorskip("pymupdf")

    pdf_path = tmp_path / "synthetic_novel.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Synthetic Novel", "author": "Example Author"})

    logo_bytes = make_dummy_image_bytes(60, 20, (190, 170, 150), fmt="PNG", mode="RGB")
    tiny_icon_bytes = make_dummy_image_bytes(24, 24, (100, 100, 200), fmt="PNG", mode="RGB")
    full_illus_bytes = make_dummy_image_bytes(420, 620, (40, 90, 140), fmt="PNG", mode="RGB")

    # Page 1: Chapter 1 with wrapped lines, hyphenation, margin header/footer, logo & tiny icon
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((220, 30), "SYNTHETIC HEADER", fontsize=9)
    p1.insert_text((290, 820), "1", fontsize=9)
    p1.insert_image(pymupdf.Rect(40, 20, 100, 40), stream=logo_bytes)
    p1.insert_image(pymupdf.Rect(500, 120, 524, 144), stream=tiny_icon_bytes)
    p1.insert_text((72, 110), "Chapter 1: Opening", fontsize=18)
    p1.insert_text((72, 160), "Lorem ipsum dolor sit amet, consectetur adipis-", fontsize=11)
    p1.insert_text((72, 174), "cing elit, sed do eiusmod tempor incididunt ut labore.", fontsize=11)
    p1.insert_text((90, 210), "Second paragraph starts with indentation and", fontsize=11)
    p1.insert_text((72, 224), "continues cleanly onto the next wrapped line.", fontsize=11)

    # Page 2: Continuation of Chapter 1 + repeated logo + margin header/footer
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((220, 30), "SYNTHETIC HEADER", fontsize=9)
    p2.insert_text((290, 820), "2", fontsize=9)
    p2.insert_image(pymupdf.Rect(40, 20, 100, 40), stream=logo_bytes)
    p2.insert_text((90, 120), "Third paragraph on the second page finishes Chapter 1.", fontsize=11)

    # Page 3: Full-page illustration page + repeated logo
    p3 = doc.new_page(width=595, height=842)
    p3.insert_image(pymupdf.Rect(40, 20, 100, 40), stream=logo_bytes)
    p3.insert_image(pymupdf.Rect(60, 80, 535, 760), stream=full_illus_bytes)

    # Page 4: Chapter 2 + repeated logo + margin header/footer
    p4 = doc.new_page(width=595, height=842)
    p4.insert_text((220, 30), "SYNTHETIC HEADER", fontsize=9)
    p4.insert_text((290, 820), "4", fontsize=9)
    p4.insert_image(pymupdf.Rect(40, 20, 100, 40), stream=logo_bytes)
    p4.insert_text((72, 110), "Chapter 2: Continuation", fontsize=18)
    p4.insert_text((72, 160), "Ut enim ad minim veniam, quis nostrud exercitation.", fontsize=11)

    doc.save(str(pdf_path))
    doc.close()
    return pdf_path
