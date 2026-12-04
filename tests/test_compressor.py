"""Unit tests for the smart PNG-to-JPEG image compressor and target-size optimizer."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from conftest import SyntheticChapter, SyntheticImage
from pingu_epubforge.tools.compressor import compress_epub


def _make_textured_png(
    width: int,
    height: int,
    *,
    mode: str = "RGB",
    transparent_corner: bool = False,
) -> bytes:
    """Generate a synthetic textured PNG where JPEG compression yields major savings."""
    image = Image.new(mode, (width, height))
    pixels = image.load()
    assert pixels is not None
    for y in range(height):
        for x in range(width):
            r = (x * 3 + y * 5 + ((x ^ y) & 31)) % 256
            g = (x * 7 + y * 2 + ((x * y) % 29)) % 256
            b = (x * 11 + y * 13 + ((x + y) % 37)) % 256
            if mode == "RGBA":
                alpha = 0 if (transparent_corner and x < 16 and y < 16) else 255
                pixels[x, y] = (r, g, b, alpha)
            else:
                pixels[x, y] = (r, g, b)

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_compress_converts_opaque_png_preserves_transparent_and_avoids_collisions(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Opaque PNGs convert to collision-safe JPEGs while transparent PNGs stay PNG."""
    opaque_rgba = _make_textured_png(220, 180, mode="RGBA", transparent_corner=False)
    trans_rgba = _make_textured_png(160, 160, mode="RGBA", transparent_corner=True)
    collision_png = _make_textured_png(220, 180, mode="RGB")

    # Existing JPEG with the same stem to test collision-safe naming.
    existing_jpg_buf = io.BytesIO()
    Image.new("RGB", (80, 80), (100, 120, 140)).save(existing_jpg_buf, format="JPEG", quality=85)
    existing_jpg = existing_jpg_buf.getvalue()

    images = [
        SyntheticImage(filename="images/opaque.png", data=opaque_rgba, media_type="image/png"),
        SyntheticImage(filename="images/trans.png", data=trans_rgba, media_type="image/png"),
        SyntheticImage(filename="images/photo.png", data=collision_png, media_type="image/png"),
        SyntheticImage(filename="images/photo.jpg", data=existing_jpg, media_type="image/jpeg"),
    ]
    chapters = [
        SyntheticChapter(
            filename="gallery.xhtml",
            title="Synthetic Gallery",
            body_html=(
                "<h1>Synthetic Gallery</h1>\n"
                '<p><img src="images/opaque.png" alt="Opaque"/></p>\n'
                '<p><img src="images/trans.png" alt="Transparent"/></p>\n'
                '<p><img src="images/photo.png" alt="Collision PNG"/></p>\n'
                '<p><img src="images/photo.jpg" alt="Existing JPG"/></p>'
            ),
        )
    ]
    epub_path = epub_builder(tmp_path / "gallery.epub", chapters=chapters, images=images)

    report = compress_epub(epub_path, quality=80)
    out_path = Path(report.output_path)

    assert out_path.name == "gallery.compressed.epub"
    assert report.audit_after.is_valid is True
    assert report.audit_after.errors == []
    assert report.converted_count == 2
    assert report.saved_bytes > 0

    with zipfile.ZipFile(out_path, "r") as zf:
        names = set(zf.namelist())
        assert "OEBPS/images/opaque.jpg" in names
        assert "OEBPS/images/opaque.png" not in names
        assert "OEBPS/images/trans.png" in names
        assert "OEBPS/images/photo.jpg" in names
        assert "OEBPS/images/photo_1.jpg" in names
        assert "OEBPS/images/photo.png" not in names

        opf_text = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'href="images/opaque.jpg" media-type="image/jpeg"' in opf_text
        assert 'href="images/photo_1.jpg" media-type="image/jpeg"' in opf_text

        gallery_html = zf.read("OEBPS/gallery.xhtml").decode("utf-8")
        assert 'src="images/opaque.jpg"' in gallery_html
        assert 'src="images/photo_1.jpg"' in gallery_html
        assert 'src="images/trans.png"' in gallery_html


def test_compress_max_height_downscaling_and_target_mb(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Downscaling respects max_height and adaptive target_mb steps down quality."""
    tall_png = _make_textured_png(300, 600, mode="RGB")
    images = [SyntheticImage(filename="images/tall.png", data=tall_png, media_type="image/png")]
    chapters = [
        SyntheticChapter(
            filename="ch1.xhtml",
            title="Chapter 1",
            body_html='<p><img src="images/tall.png" alt="Tall illustration"/></p>',
        )
    ]
    epub_path = epub_builder(tmp_path / "tall.epub", chapters=chapters, images=images)

    report = compress_epub(
        epub_path,
        output_path=tmp_path / "tall_small.epub",
        quality=85,
        max_height=300,
        max_mb=0.05,
        min_quality=65,
    )

    assert report.audit_after.is_valid is True
    assert report.target_met is True
    assert report.final_epub_bytes < report.original_epub_bytes

    with (
        zipfile.ZipFile(report.output_path, "r") as zf,
        Image.open(io.BytesIO(zf.read("OEBPS/images/tall.jpg"))) as resized,
    ):
        assert resized.size == (150, 300)
        assert resized.format == "JPEG"
