"""Unit tests for the repeated-image cleaner and combined forge pipeline."""

from __future__ import annotations

import hashlib
import io
import random
import unicodedata
import zipfile
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from conftest import SyntheticChapter, SyntheticImage, make_dummy_image_bytes
from pingu_epubforge.tools.cleaner import clean_epub
from pingu_epubforge.tools.forge import forge_epub


def _make_textured_png(width: int, height: int) -> bytes:
    """Create a deterministic synthetic photographic-noise RGBA (opaque) PNG."""
    rng = random.Random(42)
    img = Image.new("RGBA", (width, height))
    pixels = img.load()
    assert pixels is not None
    for y in range(height):
        for x in range(width):
            pixels[x, y] = (
                rng.randint(0, 255),
                rng.randint(0, 255),
                rng.randint(0, 255),
                255,
            )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_clean_dry_run_previews_candidates_without_writing(
    epub_with_repeated_images: Path,
) -> None:
    """--dry-run reports repeated image groups and writes zero files."""
    report = clean_epub(epub_with_repeated_images, dry_run=True, min_repeats=5)

    assert report.dry_run is True
    assert report.output_path is None
    assert report.audit_after is None
    assert len(report.candidates) == 1

    cand = report.candidates[0]
    assert cand.copy_count == 6
    assert cand.total_references == 6
    assert cand.width == 60
    assert cand.height == 20
    assert cand.selected is True
    assert len(report.removed_image_files) == 6
    assert not epub_with_repeated_images.with_name("repeated_images_sample.cleaned.epub").exists()


def test_clean_removes_repeated_images_and_migrates_toc_anchors(
    epub_with_repeated_images: Path,
) -> None:
    """Removing <p id='page_N'><img .../></p> migrates id to next sibling and keeps TOC valid."""
    original_bytes = epub_with_repeated_images.read_bytes()

    report = clean_epub(epub_with_repeated_images, min_repeats=5)
    assert report.output_path is not None
    out_path = Path(report.output_path)

    assert out_path.name == "repeated_images_sample.cleaned.epub"
    assert epub_with_repeated_images.read_bytes() == original_bytes
    assert len(report.removed_image_files) == 6
    assert report.removed_img_tags == 6
    assert report.removed_empty_wrappers == 6
    assert len(report.migrated_anchors) == 6
    assert all(m.strategy == "migrated_to_next_sibling" for m in report.migrated_anchors)

    assert report.audit_after is not None
    assert report.audit_after.is_valid is True
    assert report.audit_after.errors == []
    assert report.audit_after.warnings == []

    with zipfile.ZipFile(out_path, "r") as zf:
        names = set(zf.namelist())
        for idx in range(1, 7):
            assert f"OEBPS/images/header_{idx}.png" not in names
            ch_text = zf.read(f"OEBPS/chapter{idx}.xhtml").decode("utf-8")
            assert f"header_{idx}.png" not in ch_text
            assert f'<h1 id="page_{idx}">Chapter {idx}</h1>' in ch_text

        # Unique full-page illustration must remain untouched.
        assert "OEBPS/images/illustration.png" in names
        opf_text = zf.read("OEBPS/content.opf").decode("utf-8")
        assert "header_1.png" not in opf_text
        assert "illustration.png" in opf_text


def test_clean_preserves_anchor_when_next_sibling_has_id_and_keeps_prose(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Existing sibling IDs are never clobbered, and inline text next to <img> is preserved."""
    wm_bytes = make_dummy_image_bytes(50, 20, (190, 170, 150))
    images = [SyntheticImage(filename="images/watermark.png", data=wm_bytes)]

    chapters = [
        SyntheticChapter(
            filename=f"ch{idx}.xhtml",
            title=f"Chapter {idx}",
            ncx_src=f"ch{idx}.xhtml#page_{idx}",
            body_html=(
                f'<p id="page_{idx}"><img src="images/watermark.png" alt="WM"/></p>\n'
                f'<h1 id="heading_{idx}">Chapter {idx}</h1>\n'
                '<p>Lead text <img src="images/watermark.png" alt="WM"/> trailing text.</p>'
            ),
        )
        for idx in range(1, 4)
    ]
    epub_path = epub_builder(tmp_path / "shared_wm.epub", chapters=chapters, images=images)

    # Single image file referenced 6 times across 3 chapters.
    report = clean_epub(epub_path, min_repeats=5)
    assert report.output_path is not None
    assert report.audit_after is not None
    assert report.audit_after.is_valid is True
    assert report.removed_img_tags == 6
    assert len(report.migrated_anchors) == 3
    assert all(m.strategy == "preserved_empty_anchor" for m in report.migrated_anchors)

    with zipfile.ZipFile(report.output_path, "r") as zf:
        assert "OEBPS/images/watermark.png" not in zf.namelist()
        ch1 = zf.read("OEBPS/ch1.xhtml").decode("utf-8")
        assert 'id="page_1"' in ch1
        assert 'id="heading_1"' in ch1
        assert "Lead text  trailing text." in ch1


def test_clean_max_area_ratio_protects_large_repeated_illustrations(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """max_area_ratio protects full-page images while removing small margin ornaments."""
    small_header = make_dummy_image_bytes(80, 20, (120, 120, 120))
    large_plate = make_dummy_image_bytes(800, 1000, (40, 80, 120))

    images = [
        SyntheticImage(filename="images/header.png", data=small_header),
        SyntheticImage(filename="images/plate.png", data=large_plate),
    ]
    chapters = [
        SyntheticChapter(
            filename=f"ch{idx}.xhtml",
            title=f"Chapter {idx}",
            body_html=(
                '<p><img src="images/header.png" alt="Header"/></p>\n'
                f"<h1>Chapter {idx}</h1>\n"
                '<p><img src="images/plate.png" alt="Full Plate"/></p>'
            ),
        )
        for idx in range(1, 6)
    ]
    epub_path = epub_builder(tmp_path / "area_guard.epub", chapters=chapters, images=images)

    report = clean_epub(epub_path, min_repeats=5, max_area_ratio=0.5)
    assert report.output_path is not None
    assert report.audit_after is not None
    assert report.audit_after.is_valid is True

    by_selected = {c.selected: c for c in report.candidates}
    assert by_selected[True].paths == ["OEBPS/images/header.png"]
    assert by_selected[False].paths == ["OEBPS/images/plate.png"]
    assert by_selected[False].skip_reason == "exceeds_max_area_ratio"

    with zipfile.ZipFile(report.output_path, "r") as zf:
        assert "OEBPS/images/header.png" not in zf.namelist()
        assert "OEBPS/images/plate.png" in zf.namelist()


def test_clean_targets_explicit_hash_prefix_and_cleans_toc(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Passing hashes=[prefix] removes only the chosen group and clean_toc strips dot leaders."""
    img_a = make_dummy_image_bytes(40, 20, (200, 50, 50))
    img_b = make_dummy_image_bytes(40, 20, (50, 50, 200))
    hash_a = hashlib.sha256(img_a).hexdigest()

    images = [
        SyntheticImage(filename="images/a.png", data=img_a),
        SyntheticImage(filename="images/b.png", data=img_b),
    ]
    chapters = [
        SyntheticChapter(
            filename=f"ch{idx}.xhtml",
            title=f"Chapter {idx}",
            ncx_label=f"Chapter {idx} ............ {idx * 10}",
            body_html=(
                '<p><img src="images/a.png" alt="A"/></p>\n'
                '<p><img src="images/b.png" alt="B"/></p>\n'
                f"<h1>Chapter {idx}</h1>"
            ),
        )
        for idx in range(1, 6)
    ]
    epub_path = epub_builder(tmp_path / "two_groups.epub", chapters=chapters, images=images)

    report = clean_epub(epub_path, min_repeats=5, hashes=[hash_a[:12]], clean_toc=True)
    assert report.output_path is not None
    assert report.cleaned_toc_labels == 5
    assert report.removed_image_files == ["OEBPS/images/a.png"]

    with zipfile.ZipFile(report.output_path, "r") as zf:
        assert "OEBPS/images/a.png" not in zf.namelist()
        assert "OEBPS/images/b.png" in zf.namelist()
        ncx_text = zf.read("OEBPS/toc.ncx").decode("utf-8")
        assert "<text>Chapter 1</text>" in ncx_text
        assert "............" not in ncx_text


def test_forge_combined_pipeline_end_to_end(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """forge_epub cleans repeated images, fixes Kindle issues, and compresses PNGs cleanly."""
    repeated_header = make_dummy_image_bytes(60, 20, (180, 160, 140))
    big_illustration = _make_textured_png(260, 200)

    nfc_ch1 = unicodedata.normalize("NFC", "capitulo_año.xhtml")
    nfd_ch1 = unicodedata.normalize("NFD", "capitulo_año.xhtml")

    images = [
        SyntheticImage(filename=f"images/hdr_{idx}.png", data=repeated_header)
        for idx in range(1, 6)
    ]
    images.append(SyntheticImage(filename="images/cover_art.png", data=big_illustration))

    chapters = [
        SyntheticChapter(
            filename=nfc_ch1,
            zip_filename=nfd_ch1,
            title="Chapter 1",
            ncx_src=f"{nfc_ch1}#page_1",
            ncx_label="Chapter 1 .............. 5",
            xml_declaration=False,
            body_html=(
                '<p id="page_1"><img src="images/hdr_1.png" alt="Header"/></p>\n'
                "<h1>Chapter 1</h1>\n"
                '<p>Prose with footnote <a id="back_note_1" href="ch5.xhtml#note_1">[1]</a>.</p>\n'
                '<p><img src="images/cover_art.png" alt="Illustration"/></p>'
            ),
        ),
        *[
            SyntheticChapter(
                filename=f"ch{idx}.xhtml",
                title=f"Chapter {idx}",
                ncx_src=f"ch{idx}.xhtml#page_{idx}",
                body_html=(
                    f'<p id="page_{idx}"><img src="images/hdr_{idx}.png" alt="Header"/></p>\n'
                    f"<h1>Chapter {idx}</h1>\n"
                    "<p>Lorem ipsum dolor sit amet.</p>"
                ),
            )
            for idx in range(2, 5)
        ],
        SyntheticChapter(
            filename="ch5.xhtml",
            title="Notes",
            ncx_src="missing_notes.xhtml#page_5",
            ncx_label="Notes .................. 99",
            body_html=(
                '<p id="page_5"><img src="images/hdr_5.png" alt="Header"/></p>\n'
                "<h1>Notes</h1>\n"
                '<p id="note_1">Note body '
                '<a href="wrong_file.xhtml#back_note_1">Back</a>.</p>'
            ),
        ),
    ]

    src_epub = epub_builder(
        tmp_path / "messy_book.epub",
        chapters=chapters,
        images=images,
        extra_files={"OEBPS/.DS_Store": b"\x00\x00\x00\x01Bud1"},
    )

    report = forge_epub(
        src_epub,
        clean_repeated=True,
        min_repeats=5,
        fix_kindle=True,
        clean_toc=True,
        max_mb=1.0,
        quality=80,
    )

    out_path = Path(report.output_path)
    assert out_path.name == "messy_book.forged.epub"
    assert report.clean_report is not None
    assert report.fix_report is not None
    assert report.compress_report is not None
    assert report.audit_after.is_valid is True
    assert report.audit_after.errors == []
    assert report.audit_after.warnings == []
    assert report.saved_bytes > 0

    with zipfile.ZipFile(out_path, "r") as zf:
        names = set(zf.namelist())
        assert "OEBPS/capitulo_ano.xhtml" in names
        assert "OEBPS/images/cover_art.jpg" in names
        assert "OEBPS/images/cover_art.png" not in names
        assert "OEBPS/images/hdr_1.png" not in names
        assert "OEBPS/.DS_Store" not in names
        assert all(name.isascii() for name in names)


def test_clean_anchor_migration_to_parent_img_id_and_forge_repack(
    epub_builder: Callable[..., Path],
    tmp_path: Path,
) -> None:
    """Cleaner migrates id to parent when last child, handles id on <img>, and forge repacks."""
    import pytest

    wm_bytes = make_dummy_image_bytes(40, 20, (140, 140, 140))
    images = [SyntheticImage(filename="images/wm.png", data=wm_bytes)]
    chapters = [
        SyntheticChapter(
            filename="ch1.xhtml",
            title="Ch1",
            ncx_src="ch1.xhtml#end_anchor",
            body_html=(
                "<h1>Ch1</h1>\n"
                '<p><img id="img_self_id" src="images/wm.png" alt="WM"/></p>\n'
                "<p>Keep this paragraph.</p>\n"
                '<p><img src="images/wm.png" alt="WM"/></p>\n'
                '<p><img src="images/wm.png" alt="WM"/></p>\n'
                '<p><img src="images/wm.png" alt="WM"/></p>\n'
                '<div class="wrap"><p id="end_anchor"><img src="images/wm.png" alt="WM"/></p></div>'
            ),
        )
    ]
    epub_path = epub_builder(tmp_path / "anchor_edges.epub", chapters=chapters, images=images)

    report = clean_epub(epub_path, min_repeats=5)
    assert report.output_path is not None
    assert report.audit_after is not None
    assert report.audit_after.is_valid is True
    strategies = {m.strategy for m in report.migrated_anchors}
    assert "migrated_to_parent" in strategies

    with zipfile.ZipFile(report.output_path, "r") as zf:
        ch1 = zf.read("OEBPS/ch1.xhtml").decode("utf-8")
        assert 'id="end_anchor"' in ch1
        assert 'id="img_self_id"' in ch1

    # Validation checks on clean_epub
    with pytest.raises(ValueError, match="min_repeats"):
        clean_epub(epub_path, min_repeats=1)
    with pytest.raises(ValueError, match="max_area_ratio"):
        clean_epub(epub_path, max_area_ratio=1.5)

    # forge_epub with all stages disabled still produces a clean repacked EPUB
    repacked = forge_epub(
        epub_path,
        output_path=tmp_path / "repacked_only.epub",
        fix_kindle=False,
        clean_repeated=False,
        compress=False,
    )
    assert repacked.audit_after.is_valid is True
    assert repacked.clean_report is None
    assert repacked.fix_report is None
    assert repacked.compress_report is None
