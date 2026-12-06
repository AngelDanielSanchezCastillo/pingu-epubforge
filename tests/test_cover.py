"""Unit tests for EPUB cover detection, 1:1.6 normalization, custom sizes, and PDF covers."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image

from conftest import SyntheticChapter, SyntheticImage, make_dummy_image_bytes
from pingu_epubforge.core.cover_utils import normalize_cover_bytes, parse_cover_size
from pingu_epubforge.tools.compressor import compress_epub
from pingu_epubforge.tools.kindle_fixer import fix_epub
from pingu_epubforge.tools.pdf_converter import pdf_to_epub


def test_parse_cover_size_presets_custom_and_keep() -> None:
    """parse_cover_size handles presets, WxH strings, keep/none, and invalid inputs."""
    assert parse_cover_size("1600x2560") == (1600, 2560)
    assert parse_cover_size("kindle") == (1600, 2560)
    assert parse_cover_size("apple") == (1600, 2400)
    assert parse_cover_size("1200X1800") == (1200, 1800)
    assert parse_cover_size("keep") is None
    assert parse_cover_size("none") is None
    assert parse_cover_size(None) is None

    with pytest.raises(ValueError, match="Invalid cover size"):
        parse_cover_size("wide")
    with pytest.raises(ValueError, match="at least 100"):
        parse_cover_size("50x80")


def test_normalize_cover_bytes_trims_white_borders_and_crops_to_exact_ratio() -> None:
    """Wide Letter-like cover with white borders trims and center-crops to exact 1:1.6."""
    canvas = Image.new("RGB", (1000, 1300), (255, 255, 255))
    artwork = Image.new("RGB", (920, 1220), (30, 80, 140))
    canvas.paste(artwork, (40, 40))
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=92)

    out_bytes, w, h = normalize_cover_bytes(buf.getvalue(), (1600, 2560))
    assert abs((h / w) - 1.6) < 0.01
    assert h < 1260  # Trimmed white margins and never upscaled blurry pixels
    with Image.open(io.BytesIO(out_bytes)) as result:
        assert result.size == (w, h)
        assert result.format == "JPEG"

    # Tall narrow RGBA cover crops vertically (40/60) to 1:1.6 and converts cleanly to RGB JPEG.
    tall_rgba = make_dummy_image_bytes(600, 1400, (120, 60, 80, 255), fmt="PNG", mode="RGBA")
    tall_bytes, tw, th = normalize_cover_bytes(tall_rgba, (1600, 2560))
    assert abs((th / tw) - 1.6) < 0.01
    assert tw == 600
    assert len(tall_bytes) > 0


def test_fix_and_compress_cover_default_custom_and_keep(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """EPUB cover crops to 1:1.6 by default, honors custom sizes, and stays untouched with keep."""
    wide_cover = make_dummy_image_bytes(1000, 1300, (50, 100, 150), fmt="JPEG", mode="RGB")
    epub_path = epub_builder(
        tmp_path / "book_with_cover.epub",
        chapters=[
            SyntheticChapter(
                filename="ch1.xhtml",
                title="Chapter 1",
                body_html="<h1>Chapter 1</h1><p>Synthetic prose.</p>",
            )
        ],
        images=[
            SyntheticImage(
                filename="images/cover.jpg",
                data=wide_cover,
                media_type="image/jpeg",
            )
        ],
    )

    # 1. Default fix normalizes cover to 1:1.6 and adds both EPUB 2 & EPUB 3 declarations.
    fixed = fix_epub(epub_path, output_path=tmp_path / "cover_default.epub")
    assert fixed.audit_after.is_valid is True
    assert any(a.kind == "normalize_cover" for a in fixed.actions)
    with zipfile.ZipFile(fixed.output_path, "r") as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'properties="cover-image"' in opf
        assert 'name="cover"' in opf
        with Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cov:
            assert abs((cov.height / cov.width) - 1.6) < 0.01

    # 2. Custom --cover-size 600x900 (1:1.5)
    custom = compress_epub(
        epub_path,
        output_path=tmp_path / "cover_custom.epub",
        cover_size="600x900",
    )
    assert custom.audit_after.is_valid is True
    with (
        zipfile.ZipFile(custom.output_path, "r") as zf,
        Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cov,
    ):
        assert cov.size == (600, 900)

    # 3. --cover-size keep leaves cover bytes and dimensions completely untouched
    kept = compress_epub(
        epub_path,
        output_path=tmp_path / "cover_kept.epub",
        cover_size="keep",
    )
    assert kept.audit_after.is_valid is True
    with (
        zipfile.ZipFile(kept.output_path, "r") as zf,
        Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cov,
    ):
        assert cov.size == (1000, 1300)


def test_pdf_to_epub_detects_page1_cover_and_honors_cover_size_options(
    tmp_path: Path,
) -> None:
    """pdf2epub extracts page-1 full artwork as EPUB cover with 1:1.6 default or keep/no-cover."""
    pymupdf = pytest.importorskip("pymupdf")

    pdf_path = tmp_path / "novel_with_cover.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Covered Novel", "author": "Example Author"})

    cover_art = make_dummy_image_bytes(1000, 1400, (70, 90, 160), fmt="PNG", mode="RGB")
    p1 = doc.new_page(width=595, height=842)
    p1.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=cover_art)

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 110), "Chapter 1: Beginning", fontsize=18)
    p2.insert_text(
        (72, 160), "Lorem ipsum dolor sit amet, consectetur adipiscing elit.", fontsize=11
    )

    doc.save(str(pdf_path))
    doc.close()

    # Default: page-1 image becomes 1:1.6 cover, NOT duplicated as illustration_001
    rep_default = pdf_to_epub(pdf_path, output_path=tmp_path / "with_cover.epub")
    assert rep_default.has_cover is True
    assert rep_default.illustrations_kept == 0
    assert rep_default.cover_dimensions is not None
    cw, ch = rep_default.cover_dimensions
    assert abs((ch / cw) - 1.6) < 0.01
    assert rep_default.audit_after.is_valid is True

    with zipfile.ZipFile(rep_default.output_path, "r") as zf:
        names = set(zf.namelist())
        assert "OEBPS/cover.xhtml" in names
        assert "OEBPS/images/cover.jpg" in names
        assert "OEBPS/illustration_001.xhtml" not in names
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'properties="cover-image"' in opf
        assert '<meta name="cover" content="cover-image"/>' in opf

    # Opt-out: --cover-size keep preserves original 1000x1400 cover aspect ratio
    rep_keep = pdf_to_epub(pdf_path, output_path=tmp_path / "keep_cover.epub", cover_size="keep")
    assert rep_keep.has_cover is True
    assert rep_keep.cover_dimensions == (1000, 1400)
    assert rep_keep.audit_after.is_valid is True

    # Opt-out: extract_cover=False leaves page 1 as a normal illustration
    rep_no_cov = pdf_to_epub(pdf_path, output_path=tmp_path / "no_cover.epub", extract_cover=False)
    assert rep_no_cov.has_cover is False
    assert rep_no_cov.illustrations_kept == 1
    assert rep_no_cov.audit_after.is_valid is True


def test_png_cover_converts_to_jpg_and_updates_svg_viewbox(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Normalizing a PNG cover converts it to JPEG and updates cover.xhtml SVG viewBox."""
    png_cover = make_dummy_image_bytes(1000, 1200, (60, 120, 90), fmt="PNG", mode="RGB")
    epub_path = epub_builder(
        tmp_path / "png_cover_book.epub",
        chapters=[
            SyntheticChapter(
                filename="titlepage.xhtml",
                title="Cover",
                body_html=(
                    '<svg xmlns="http://www.w3.org/2000/svg" '
                    'xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 1000 1200">'
                    '<image width="1000" height="1200" xlink:href="images/cover.png"/>'
                    "</svg>"
                ),
            )
        ],
        images=[
            SyntheticImage(filename="images/cover.png", data=png_cover, media_type="image/png")
        ],
    )

    fixed = fix_epub(epub_path, output_path=tmp_path / "png_cover_fixed.epub")
    assert fixed.audit_after.is_valid is True
    with zipfile.ZipFile(fixed.output_path, "r") as zf:
        assert "OEBPS/images/cover.jpg" in zf.namelist()
        assert "OEBPS/images/cover.png" not in zf.namelist()
        tp = zf.read("OEBPS/titlepage.xhtml").decode("utf-8")
        assert "images/cover.jpg" in tp
        assert 'viewBox="0 0 750 1200"' in tp


def test_pdf_cover_found_within_first_5_pages_and_svg_illustration_alignment(
    tmp_path: Path,
) -> None:
    """Cover uses 1:1.6; illustrations keep native ratio or fit 3:4 screen when opted in."""
    pymupdf = pytest.importorskip("pymupdf")

    pdf_path = tmp_path / "frontmatter_and_illus.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Frontmatter Book", "author": "Example Author"})

    # Page 1: short dedication; Page 2: short credits; Page 3: full-page cover!
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 140), "Dedication: To all synthetic readers.", fontsize=12)

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 140), "Credits and acknowledgments.", fontsize=12)

    cover_art = make_dummy_image_bytes(1000, 1400, (50, 70, 130), fmt="PNG", mode="RGB")
    p3 = doc.new_page(width=595, height=842)
    p3.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=cover_art)

    # Page 4: Chapter 1 text
    p4 = doc.new_page(width=595, height=842)
    p4.insert_text((72, 110), "Chapter 1: Start", fontsize=18)
    p4.insert_text(
        (72, 160), "Lorem ipsum dolor sit amet, consectetur adipiscing elit.", fontsize=11
    )

    # Page 5: Portrait illustration (1000x1420 -> ratio 1.42)
    portrait_art = make_dummy_image_bytes(1000, 1420, (80, 120, 90), fmt="PNG", mode="RGB")
    p5 = doc.new_page(width=595, height=842)
    p5.insert_image(pymupdf.Rect(20, 40, 575, 800), stream=portrait_art)

    # Page 6: Landscape/horizontal illustration (1200x700 -> NEVER cropped, centered in SVG!)
    landscape_art = make_dummy_image_bytes(1200, 700, (140, 90, 60), fmt="PNG", mode="RGB")
    p6 = doc.new_page(width=595, height=842)
    p6.insert_image(pymupdf.Rect(20, 200, 575, 530), stream=landscape_art)

    doc.save(str(pdf_path))
    doc.close()

    # 1. Default fit_illustrations=False: cover is 1:1.6, illustrations stay uncropped & centered
    rep = pdf_to_epub(pdf_path, output_path=tmp_path / "aligned.epub")
    assert rep.has_cover is True
    assert rep.cover_dimensions is not None
    assert abs((rep.cover_dimensions[1] / rep.cover_dimensions[0]) - 1.6) < 0.01
    assert rep.illustrations_kept == 2
    assert rep.audit_after.is_valid is True

    with zipfile.ZipFile(rep.output_path, "r") as zf:
        with Image.open(io.BytesIO(zf.read("OEBPS/images/illustration_001.jpg"))) as im1:
            assert im1.size == (1000, 1420)  # Portrait illustration preserved uncropped by default!
        with Image.open(io.BytesIO(zf.read("OEBPS/images/illustration_002.jpg"))) as im2:
            assert im2.size == (1200, 700)  # Horizontal artwork preserved uncropped!

        illus1_html = zf.read("OEBPS/illustration_001.xhtml").decode("utf-8")
        assert 'preserveAspectRatio="xMidYMid meet"' in illus1_html
        assert 'viewBox="0 0 1000 1420"' in illus1_html

        illus2_html = zf.read("OEBPS/illustration_002.xhtml").decode("utf-8")
        assert 'preserveAspectRatio="xMidYMid meet"' in illus2_html
        assert 'viewBox="0 0 1200 700"' in illus2_html

    # 2. Opt-in fit_illustrations=True fits portrait art to 3:4 screen standard (1:1.333), NOT 1:1.6
    rep_fit = pdf_to_epub(
        pdf_path,
        output_path=tmp_path / "fitted_screen.epub",
        fit_illustrations=True,
    )
    assert rep_fit.audit_after.is_valid is True
    with zipfile.ZipFile(rep_fit.output_path, "r") as zf:
        with Image.open(io.BytesIO(zf.read("OEBPS/images/illustration_001.jpg"))) as im1_fit:
            assert abs((im1_fit.height / im1_fit.width) - (4 / 3)) < 0.01
        with Image.open(io.BytesIO(zf.read("OEBPS/images/illustration_002.jpg"))) as im2_fit:
            assert im2_fit.size == (1200, 700)


def test_fix_epub_centers_standalone_illustrations_and_fits_portrait_only(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """fix_epub centers illustrations uncropped by default; fit_illustrations=True uses 3:4."""
    portrait = make_dummy_image_bytes(1000, 1450, (70, 110, 150), fmt="JPEG", mode="RGB")
    landscape = make_dummy_image_bytes(1400, 900, (150, 90, 70), fmt="JPEG", mode="RGB")
    epub_path = epub_builder(
        tmp_path / "epub_with_illus.epub",
        chapters=[
            SyntheticChapter(
                filename="ch1.xhtml",
                title="Chapter 1",
                ncx_src="ch1.xhtml#page_1",
                body_html=(
                    '<p id="page_1"><img src="images/port.jpg" alt="Portrait"/></p>\n'
                    '<p id="page_2"><img src="images/land.jpg" alt="Landscape"/></p>\n'
                    "<h1>Chapter 1</h1><p>Body paragraph.</p>"
                ),
            )
        ],
        images=[
            SyntheticImage(filename="images/port.jpg", data=portrait, media_type="image/jpeg"),
            SyntheticImage(filename="images/land.jpg", data=landscape, media_type="image/jpeg"),
        ],
    )

    # Default fit_illustrations=False: centers cleanly, keeps original dimensions uncropped
    rep = fix_epub(epub_path, output_path=tmp_path / "aligned_epub.epub")
    assert rep.audit_after.is_valid is True
    assert any(a.kind == "align_illustrations" for a in rep.actions)

    with zipfile.ZipFile(rep.output_path, "r") as zf:
        ch1 = zf.read("OEBPS/ch1.xhtml").decode("utf-8")
        assert 'id="page_1"' in ch1
        assert "align-items: center" in ch1
        with Image.open(io.BytesIO(zf.read("OEBPS/images/port.jpg"))) as im_p:
            assert im_p.size == (1000, 1450)
        with Image.open(io.BytesIO(zf.read("OEBPS/images/land.jpg"))) as im_l:
            assert im_l.size == (1400, 900)

    # Opt-in fit_illustrations=True: fits portrait to 3:4 screen ratio (1:1.333), landscape intact
    rep_fit = fix_epub(epub_path, output_path=tmp_path / "fitted_epub.epub", fit_illustrations=True)
    assert rep_fit.audit_after.is_valid is True
    with zipfile.ZipFile(rep_fit.output_path, "r") as zf:
        with Image.open(io.BytesIO(zf.read("OEBPS/images/port.jpg"))) as im_p2:
            assert abs((im_p2.height / im_p2.width) - (4 / 3)) < 0.01
        with Image.open(io.BytesIO(zf.read("OEBPS/images/land.jpg"))) as im_l2:
            assert im_l2.size == (1400, 900)


def test_fix_epub_upgrades_single_image_xhtml_to_centered_svg_and_accepts_external_tiff_cover(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Dedicated single-image XHTML upgrades to centered SVG preserving IDs; TIFF cover works."""
    landscape = make_dummy_image_bytes(1400, 900, (120, 80, 50), fmt="JPEG", mode="RGB")
    epub_path = epub_builder(
        tmp_path / "single_img_page.epub",
        chapters=[
            SyntheticChapter(
                filename="plate.xhtml",
                title="Plate 1",
                ncx_src="plate.xhtml#calibre_pb_1",
                body_html=(
                    '<p id="calibre_pb_1" class="p_img"><img src="images/plate.jpg" alt="P"/></p>\n'
                    '<p class="block_1"></p>'
                ),
            ),
            SyntheticChapter(
                filename="ch1.xhtml",
                title="Chapter 1",
                body_html="<h1>Chapter 1</h1><p>Prose.</p>",
            ),
        ],
        images=[
            SyntheticImage(filename="images/plate.jpg", data=landscape, media_type="image/jpeg")
        ],
    )

    tiff_cover = tmp_path / "external_cover.tiff"
    Image.new("RGB", (1000, 1400), (40, 70, 130)).save(tiff_cover, format="TIFF")

    rep = fix_epub(
        epub_path,
        output_path=tmp_path / "svg_and_tiff.epub",
        cover_image=tiff_cover,
    )
    assert rep.audit_after.is_valid is True
    with zipfile.ZipFile(rep.output_path, "r") as zf:
        plate_html = zf.read("OEBPS/plate.xhtml").decode("utf-8")
        assert 'preserveAspectRatio="xMidYMid meet"' in plate_html
        assert 'viewBox="0 0 1400 900"' in plate_html
        assert 'id="calibre_pb_1"' in plate_html

        assert "OEBPS/images/cover.jpg" in zf.namelist()
        with Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cov:
            assert cov.format == "JPEG"
            assert abs((cov.height / cov.width) - 1.6) < 0.01


def test_pdf_sidecar_tiff_cover_and_explicit_cover_page_validation(tmp_path: Path) -> None:
    """Sidecar .tiff next to PDF becomes JPEG cover; explicit cover_page validates image."""
    pymupdf = pytest.importorskip("pymupdf")

    pdf_path = tmp_path / "my_book.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Sidecar Book", "author": "Example Author"})

    # Page 1: text only (no image)
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 110), "Chapter 1: Intro", fontsize=18)
    p1.insert_text((72, 160), "Lorem ipsum dolor sit amet.", fontsize=11)

    # Page 2: illustration
    p2_art = make_dummy_image_bytes(900, 1300, (90, 50, 120), fmt="PNG", mode="RGB")
    p2 = doc.new_page(width=595, height=842)
    p2.insert_image(pymupdf.Rect(20, 20, 575, 820), stream=p2_art)

    doc.save(str(pdf_path))
    doc.close()

    # 1. Place sidecar TIFF with matching stem next to PDF -> auto-picked as JPEG cover!
    sidecar_tiff = tmp_path / "my_book.tiff"
    Image.new("RGB", (1100, 1500), (20, 90, 60)).save(sidecar_tiff, format="TIFF")

    rep_sidecar = pdf_to_epub(pdf_path, output_path=tmp_path / "from_sidecar.epub")
    assert rep_sidecar.has_cover is True
    assert rep_sidecar.illustrations_kept == 1  # Page 2 art stays an internal illustration
    assert rep_sidecar.cover_dimensions is not None
    cw, ch = rep_sidecar.cover_dimensions
    assert abs((ch / cw) - 1.6) < 0.01
    assert rep_sidecar.audit_after.is_valid is True

    with (
        zipfile.ZipFile(rep_sidecar.output_path, "r") as zf,
        Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cov,
    ):
        assert cov.format == "JPEG"

    # 2. Explicit cover_page=2 extracts page 2 image as cover
    rep_p2 = pdf_to_epub(pdf_path, output_path=tmp_path / "from_page2.epub", cover_page=2)
    assert rep_p2.has_cover is True
    assert rep_p2.illustrations_kept == 0
    assert rep_p2.audit_after.is_valid is True

    # 3. Explicit cover_page=1 (text-only page with NO image) raises clear ValueError
    with pytest.raises(ValueError, match="does not contain an image"):
        pdf_to_epub(pdf_path, output_path=tmp_path / "bad_p1.epub", cover_page=1)

    # 4. Out-of-range cover_page raises ValueError
    with pytest.raises(ValueError, match="out of range"):
        pdf_to_epub(pdf_path, output_path=tmp_path / "bad_p9.epub", cover_page=9)


def test_pdf_ignores_offpage_pasteboard_image_and_prefers_portrait_or_index(
    tmp_path: Path,
) -> None:
    """Off-page pasteboard images are ignored; portrait cover is preferred; index works."""
    pymupdf = pytest.importorskip("pymupdf")

    pdf_path = tmp_path / "pasteboard_cover.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Pasteboard Book", "author": "Example Author"})

    # Distinct colors so we can assert WHICH image became the cover
    portrait_cover = Image.new("RGB", (600, 900), (220, 30, 30))
    buf_port = io.BytesIO()
    portrait_cover.save(buf_port, format="PNG")

    offpage_landscape = Image.new("RGB", (1400, 900), (30, 30, 220))
    buf_land = io.BytesIO()
    offpage_landscape.save(buf_land, format="PNG")

    # Page 1: visible portrait cover (red) + completely off-canvas horizontal image (blue)
    p1 = doc.new_page(width=420, height=580)
    p1.insert_image(pymupdf.Rect(0, 0, 420, 580), stream=buf_port.getvalue())
    p1.insert_image(pymupdf.Rect(700, -50, 1450, 480), stream=buf_land.getvalue())

    # Page 2: two visible images — horizontal banner on top (blue), portrait below (green)
    portrait_green = Image.new("RGB", (500, 750), (30, 200, 30))
    buf_green = io.BytesIO()
    portrait_green.save(buf_green, format="PNG")

    p2 = doc.new_page(width=500, height=800)
    p2.insert_image(pymupdf.Rect(20, 20, 480, 320), stream=buf_land.getvalue())
    p2.insert_image(pymupdf.Rect(50, 340, 450, 780), stream=buf_green.getvalue())

    # Page 3: story text
    p3 = doc.new_page(width=500, height=800)
    p3.insert_text((72, 110), "Chapter 1: Beginning", fontsize=18)
    p3.insert_text((72, 160), "Lorem ipsum dolor sit amet.", fontsize=11)

    doc.save(str(pdf_path))
    doc.close()

    # 1. Auto-detect ignores off-page blue image on page 1 and picks the red portrait cover
    rep_auto = pdf_to_epub(pdf_path, output_path=tmp_path / "auto_clipped.epub")
    assert rep_auto.has_cover is True
    assert rep_auto.audit_after.is_valid is True
    # Only the 2 visible images on page 2 remain as illustrations (off-page blue is skipped!)
    assert rep_auto.illustrations_kept == 2
    with (
        zipfile.ZipFile(rep_auto.output_path, "r") as zf,
        Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cov,
    ):
        px = cov.getpixel((cov.width // 2, cov.height // 2))
        assert isinstance(px, tuple) and px[0] > 180 and px[2] < 80

    # 2. cover_page=2 (auto) prefers the visible portrait (green) over horizontal (blue)
    rep_p2_auto = pdf_to_epub(pdf_path, output_path=tmp_path / "p2_auto.epub", cover_page=2)
    with (
        zipfile.ZipFile(rep_p2_auto.output_path, "r") as zf,
        Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cov,
    ):
        px = cov.getpixel((cov.width // 2, cov.height // 2))
        assert isinstance(px, tuple) and px[1] > 150 and px[2] < 80

    # 3. cover_page=2 + cover_image_index=1 explicitly picks the 1st visible image (blue)
    rep_p2_idx1 = pdf_to_epub(
        pdf_path,
        output_path=tmp_path / "p2_idx1.epub",
        cover_page=2,
        cover_image_index=1,
    )
    with (
        zipfile.ZipFile(rep_p2_idx1.output_path, "r") as zf,
        Image.open(io.BytesIO(zf.read("OEBPS/images/cover.jpg"))) as cov,
    ):
        px = cov.getpixel((cov.width // 2, cov.height // 2))
        assert isinstance(px, tuple) and px[2] > 180 and px[0] < 80

    # 4. Out-of-range cover_image_index raises clear ValueError
    with pytest.raises(ValueError, match="out of range"):
        pdf_to_epub(
            pdf_path,
            output_path=tmp_path / "p2_bad_idx.epub",
            cover_page=2,
            cover_image_index=5,
        )


def test_rotate_landscape_illustrations_pixel_orientation_and_epub_svg_update(
    tmp_path: Path,
) -> None:
    """rotate_landscape='ccw'/'cw' rotates horizontal art 90 deg and updates SVG viewBox."""
    from pingu_epubforge.core.cover_utils import rotate_landscape_image

    # Synthetic 800x500 landscape image with RED top half and BLUE bottom half
    img = Image.new("RGB", (800, 500), (0, 0, 255))
    for y in range(250):
        for x in range(800):
            img.putpixel((x, y), (255, 0, 0))

    # CCW (ROTATE_90): top (RED) moves to LEFT edge, dimensions become 500x800
    ccw_img, did_ccw = rotate_landscape_image(img, "ccw")
    assert did_ccw is True
    assert ccw_img.size == (500, 800)
    assert ccw_img.getpixel((10, 400)) == (255, 0, 0)
    assert ccw_img.getpixel((490, 400)) == (0, 0, 255)

    # CW (ROTATE_270): top (RED) moves to RIGHT edge, dimensions become 500x800
    cw_img, did_cw = rotate_landscape_image(img, "cw")
    assert did_cw is True
    assert cw_img.size == (500, 800)
    assert cw_img.getpixel((490, 400)) == (255, 0, 0)
    assert cw_img.getpixel((10, 400)) == (0, 0, 255)

    # End-to-end PDF conversion with rotate_landscape="ccw" + fit_illustrations=False and True
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "landscape_rotate.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Landscape Rotate Test", "author": "Example Author"})

    cover_art = make_dummy_image_bytes(1000, 1400, (40, 60, 120), fmt="PNG", mode="RGB")
    p1 = doc.new_page(width=595, height=842)
    p1.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=cover_art)

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 110), "Chapter 1", fontsize=18)
    p2.insert_text((72, 150), "Prose before spread.", fontsize=11)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    p3 = doc.new_page(width=842, height=595)
    p3.insert_image(pymupdf.Rect(20, 20, 822, 575), stream=buf.getvalue())

    doc.save(str(pdf_path))
    doc.close()

    # 1. rotate_landscape="ccw" without fit -> 500x800 uncropped, SVG viewBox updated
    rep_rot = pdf_to_epub(pdf_path, output_path=tmp_path / "rot_ccw.epub", rotate_landscape="ccw")
    assert rep_rot.audit_after.is_valid is True
    with zipfile.ZipFile(rep_rot.output_path, "r") as zf:
        with Image.open(io.BytesIO(zf.read("OEBPS/images/illustration_001.jpg"))) as im_rot:
            assert im_rot.size == (500, 800)
        illus_html = zf.read("OEBPS/illustration_001.xhtml").decode("utf-8")
        assert 'viewBox="0 0 500 800"' in illus_html

    # 2. rotate_landscape="cw" + fit_illustrations=True -> rotated AND fitted to 3:4 screen ratio
    rep_rot_fit = pdf_to_epub(
        pdf_path,
        output_path=tmp_path / "rot_cw_fit.epub",
        rotate_landscape="cw",
        fit_illustrations=True,
    )
    assert rep_rot_fit.audit_after.is_valid is True
    with (
        zipfile.ZipFile(rep_rot_fit.output_path, "r") as zf,
        Image.open(io.BytesIO(zf.read("OEBPS/images/illustration_001.jpg"))) as im_rf,
    ):
        assert im_rf.height > im_rf.width
        assert abs((im_rf.height / im_rf.width) - (4 / 3)) < 0.01

    # 3. fix_epub on an already-SVG EPUB rotates landscape illustration and updates viewBox
    rep_nonrot = pdf_to_epub(pdf_path, output_path=tmp_path / "base_nonrot.epub")
    rep_fixed_rot = fix_epub(
        rep_nonrot.output_path,
        output_path=tmp_path / "fixed_rot_ccw.epub",
        rotate_landscape="ccw",
    )
    assert rep_fixed_rot.audit_after.is_valid is True
    with zipfile.ZipFile(rep_fixed_rot.output_path, "r") as zf:
        with Image.open(io.BytesIO(zf.read("OEBPS/images/illustration_001.jpg"))) as im_fx:
            assert im_fx.size == (500, 800)
        fx_html = zf.read("OEBPS/illustration_001.xhtml").decode("utf-8")
        assert 'viewBox="0 0 500 800"' in fx_html

    # 4. Invalid rotate_landscape raises ValueError
    with pytest.raises(ValueError, match="Invalid rotate_landscape mode"):
        pdf_to_epub(pdf_path, output_path=tmp_path / "bad_rot.epub", rotate_landscape="upside")
