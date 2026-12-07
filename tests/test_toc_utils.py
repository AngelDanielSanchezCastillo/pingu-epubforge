"""Synthetic unit tests for inline printed Table of Contents reconstruction & linking."""

from __future__ import annotations

import zipfile
from pathlib import Path

from pingu_epubforge.core.toc_utils import (
    ChapterTarget,
    InlineTocEntry,
    default_toc_title_for_language,
    is_inline_toc_heading,
    link_toc_entries,
    match_toc_entry_to_chapter,
    parse_flattened_toc_paragraph,
    parse_toc_entry_line,
    resolve_toc_title,
)
from pingu_epubforge.tools.kindle_fixer import fix_epub


def test_parse_toc_entry_line_leaders_and_safety() -> None:
    """Valid leader+page lines parse cleanly; dialogue and normal prose are rejected."""
    assert parse_toc_entry_line("Prólogo ................. 3") == InlineTocEntry(
        label="Prólogo", page_label="3"
    )
    assert parse_toc_entry_line("Capítulo 1 . . . . . . 12") == InlineTocEntry(
        label="Capítulo 1", page_label="12"
    )
    assert parse_toc_entry_line("Chapter II ------------ 24") == InlineTocEntry(
        label="Chapter II", page_label="24"
    )
    assert parse_toc_entry_line("Preface ______________ iv") == InlineTocEntry(
        label="Preface", page_label="iv"
    )
    assert parse_toc_entry_line("Epílogo ……… 108") == InlineTocEntry(
        label="Epílogo", page_label="108"
    )

    # Safety: never match dialogue, questions, or ordinary prose with ellipses
    assert parse_toc_entry_line("—Espera... 3 segundos") is None
    assert parse_toc_entry_line("—…… No lo sé.") is None
    assert parse_toc_entry_line('"¿En serio... 2?"') is None
    assert parse_toc_entry_line("Wait... I think so") is None
    assert parse_toc_entry_line("Normal sentence ending with period.") is None


def test_parse_flattened_toc_paragraph() -> None:
    """Flattened printed TOC paragraphs split into heading + clean entries."""
    raw = (
        "Contenido Prólogo ................. 3 "
        "Capítulo 1 ................. 8 "
        "Capítulo 2 ................. 26"
    )
    parsed = parse_flattened_toc_paragraph(raw)
    assert parsed is not None
    heading, entries = parsed
    assert heading == "Contenido"
    assert [e.label for e in entries] == ["Prólogo", "Capítulo 1", "Capítulo 2"]
    assert [e.page_label for e in entries] == ["3", "8", "26"]

    # Single entry or narrative prose after last number must be rejected
    assert parse_flattened_toc_paragraph("Capítulo 1 ........... 8") is None
    assert (
        parse_flattened_toc_paragraph(
            "Prólogo ....... 3 Capítulo 1 ....... 8 y luego continuó la historia."
        )
        is None
    )


def test_is_inline_toc_heading() -> None:
    """Recognizes multilingual printed TOC headings."""
    assert is_inline_toc_heading("Contenido") is True
    assert is_inline_toc_heading("Índice:") is True
    assert is_inline_toc_heading("Table of Contents") is True
    assert is_inline_toc_heading("Capítulo 1") is False


def test_match_and_link_toc_entries() -> None:
    """Matches exact, accented, prefix, and Roman/Arabic chapters without false links."""
    targets = [
        ChapterTarget(title="Prólogo", href="chapter_002.xhtml"),
        ChapterTarget(title="Capítulo 1 — El Comienzo", href="chapter_003.xhtml"),
        ChapterTarget(title="Capítulo 2 — El Viaje", href="chapter_004.xhtml"),
    ]

    assert match_toc_entry_to_chapter("Prologo", targets) == targets[0]
    assert match_toc_entry_to_chapter("Capítulo 1", targets) == targets[1]
    assert match_toc_entry_to_chapter("Capítulo II", targets) == targets[2]
    assert match_toc_entry_to_chapter("Apéndice Desconocido", targets) is None

    entries = [
        InlineTocEntry(label="Prólogo", page_label="3"),
        InlineTocEntry(label="Capítulo 1", page_label="8"),
        InlineTocEntry(label="Extra", page_label="99"),
    ]
    linked, count = link_toc_entries(entries, targets)
    assert count == 2
    assert linked[0].href == "chapter_002.xhtml"
    assert linked[1].href == "chapter_003.xhtml"
    assert linked[2].href is None


def test_fix_epub_rebuilds_inline_toc_and_preserves_anchors(tmp_path: Path) -> None:
    """fix_epub(rebuild_inline_toc=True) converts flattened TOC <p> into linked <ol> safely."""
    from conftest import SyntheticChapter, build_synthetic_epub

    epub_in = build_synthetic_epub(
        tmp_path / "inline_toc_input.epub",
        chapters=[
            SyntheticChapter(
                filename="index_page.xhtml",
                title="Índice",
                body_html=(
                    '  <h1 id="idx">Índice</h1>\n'
                    '  <p id="toc_anchor">Contenido Prólogo ........... 3 '
                    "Capítulo 1 ........... 8 Capítulo 2 ........... 15 "
                    "Extra ........... 40</p>\n"
                    "  <p>—Espera... no te vayas todavía.</p>\n"
                ),
            ),
            SyntheticChapter(
                filename="ch1.xhtml",
                title="Prólogo",
                body_html='  <h1 id="p0">Prólogo</h1>\n  <p>Texto inicial.</p>\n',
            ),
            SyntheticChapter(
                filename="ch2.xhtml",
                title="Capítulo 1 — Inicio",
                body_html='  <h1 id="c1">Capítulo 1 — Inicio</h1>\n  <p>Texto uno.</p>\n',
            ),
            SyntheticChapter(
                filename="ch3.xhtml",
                title="Capítulo 2 — Cierre",
                body_html='  <h1 id="c2">Capítulo 2 — Cierre</h1>\n  <p>Texto dos.</p>\n',
            ),
        ],
    )

    out_epub = tmp_path / "inline_toc_fixed.epub"
    report = fix_epub(epub_in, output_path=out_epub, rebuild_inline_toc=True)

    assert report.audit_after.is_valid is True
    assert any(a.kind == "rebuild_inline_toc" for a in report.actions)

    with zipfile.ZipFile(out_epub, "r") as zf:
        idx_html = zf.read("OEBPS/index_page.xhtml").decode("utf-8")
        assert '<ol class="inline-toc">' in idx_html
        assert 'id="toc_anchor"' in idx_html
        assert 'href="ch1.xhtml#p0"' in idx_html or 'href="ch1.xhtml"' in idx_html
        assert 'href="ch2.xhtml#c1"' in idx_html or 'href="ch2.xhtml"' in idx_html
        assert 'href="ch3.xhtml#c2"' in idx_html or 'href="ch3.xhtml"' in idx_html
        assert "<li>Extra</li>" in idx_html
        assert "..........." not in idx_html
        # Dialogue paragraph with ellipsis must remain untouched
        assert "—Espera... no te vayas todavía." in idx_html


def test_language_aware_toc_title_resolution() -> None:
    """TOC title resolves with priority explicit -> detected -> language standard."""
    assert default_toc_title_for_language("es-MX") == "Contenido"
    assert default_toc_title_for_language("en-US") == "Contents"
    assert default_toc_title_for_language("fr") == "Table des matières"
    assert default_toc_title_for_language("unknown") == "Contents"

    assert resolve_toc_title("Índice", "Contenido", "es") == ("Índice", False)
    assert resolve_toc_title(None, "Sumario", "es") == ("Sumario", False)
    assert resolve_toc_title(None, None, "es") == ("Contenido", True)
    assert resolve_toc_title(None, None, "en") == ("Contents", True)


def test_fix_epub_standalone_toc_and_title_page_on_epub_without_toc(
    valid_epub: Path,
    tmp_path: Path,
) -> None:
    """fix_epub(toc_page='standalone', title_page=True) adds titlepage + contents cleanly."""
    out_epub = tmp_path / "with_frontmatter.epub"
    report = fix_epub(
        valid_epub,
        output_path=out_epub,
        toc_page="standalone",
        title_page=True,
    )

    assert report.audit_after.is_valid is True
    assert report.toc_page_title == "Contents"
    assert report.toc_title_fallback_used is True
    kinds = {a.kind for a in report.actions}
    assert "add_title_page" in kinds
    assert "add_toc_page" in kinds

    with zipfile.ZipFile(out_epub, "r") as zf:
        names = set(zf.namelist())
        assert "OEBPS/titlepage.xhtml" in names
        assert "OEBPS/contents.xhtml" in names
        tp = zf.read("OEBPS/titlepage.xhtml").decode("utf-8")
        assert 'class="title-page"' in tp
        assert "Sample Synthetic Book" in tp
        toc_html = zf.read("OEBPS/contents.xhtml").decode("utf-8")
        assert '<ol class="inline-toc">' in toc_html
        assert 'href="chapter1.xhtml' in toc_html

    # Re-running with title_page=True must not duplicate titlepage.xhtml
    out_again = tmp_path / "with_frontmatter_again.epub"
    report_again = fix_epub(out_epub, output_path=out_again, title_page=True)
    assert report_again.audit_after.is_valid is True
    assert not any(a.kind == "add_title_page" for a in report_again.actions)


def test_fix_epub_extracts_existing_linked_dot_leader_toc_without_duplicating(
    tmp_path: Path,
) -> None:
    """Linked <p><a>Title ..... N</a></p> TOC blocks extract cleanly into one contents.xhtml."""
    from conftest import SyntheticChapter, build_synthetic_epub

    epub_in = build_synthetic_epub(
        tmp_path / "calibre_linked_toc.epub",
        language="und",
        chapters=[
            SyntheticChapter(
                filename="split_000.xhtml",
                title="Parte 1",
                body_html=(
                    '  <p id="page_7">Contenido</p>\n'
                    '  <p><a href="split_000.xhtml#p10">Capítulo 1: Inicio .......... 10</a></p>\n'
                    '  <p><a href="split_000.xhtml#p20">Capítulo 2: Viaje ........... 20</a></p>\n'
                    '  <p><a href="split_001.xhtml#p30">Capítulo 3: Final ........... 30</a></p>\n'
                    '  <h2 id="p10">Capítulo 1: Inicio</h2>\n'
                    "  <p>Texto del capítulo uno.</p>\n"
                    '  <h2 id="p20">Capítulo 2: Viaje</h2>\n'
                    "  <p>Texto del capítulo dos.</p>\n"
                ),
            ),
            SyntheticChapter(
                filename="split_001.xhtml",
                title="Capítulo 3: Final",
                body_html='  <h2 id="p30">Capítulo 3: Final</h2>\n  <p>Texto tres.</p>\n',
            ),
        ],
    )

    out_epub = tmp_path / "calibre_linked_toc_fixed.epub"
    report = fix_epub(epub_in, output_path=out_epub, toc_page="standalone", clean_toc=True)

    assert report.audit_after.is_valid is True
    # Original printed heading "Contenido" is preserved (even with language="und")
    assert report.toc_page_title == "Contenido"
    assert report.toc_title_fallback_used is False

    with zipfile.ZipFile(out_epub, "r") as zf:
        contents = zf.read("OEBPS/contents.xhtml").decode("utf-8")
        assert '<h1 id="contents-heading">Contenido</h1>' in contents
        assert 'href="split_000.xhtml#p10">Capítulo 1: Inicio</a>' in contents
        assert 'href="split_000.xhtml#p20">Capítulo 2: Viaje</a>' in contents
        assert 'href="split_001.xhtml#p30">Capítulo 3: Final</a>' in contents
        assert ".........." not in contents

        # Original split_000.xhtml must NOT keep the old dot-leader TOC (no duplicate TOC!)
        split0 = zf.read("OEBPS/split_000.xhtml").decode("utf-8")
        assert ".........." not in split0
        assert 'id="page_7"' in split0
        assert "Texto del capítulo uno." in split0


def test_fix_epub_standalone_toc_preserves_multi_anchor_ncx_chapters(tmp_path: Path) -> None:
    """When generating contents.xhtml from toc.ncx, all anchored chapters in one file are kept."""
    from conftest import SyntheticChapter, build_synthetic_epub

    epub_in = build_synthetic_epub(
        tmp_path / "multi_anchor_ncx.epub",
        chapters=[
            SyntheticChapter(
                filename="split_000.xhtml",
                title="Capítulo 1",
                ncx_src="split_000.xhtml#c1",
                body_html=(
                    '  <h1 id="c1">Capítulo 1</h1><p>Uno.</p>\n'
                    '  <h1 id="c2">Capítulo 2</h1><p>Dos.</p>\n'
                    '  <h1 id="c3">Capítulo 3</h1><p>Tres.</p>\n'
                ),
            ),
        ],
    )

    # Inject 3 navPoints pointing to 3 anchors inside the same split_000.xhtml
    with zipfile.ZipFile(epub_in, "r") as zf_in:
        files = {name: zf_in.read(name) for name in zf_in.namelist()}
    files["OEBPS/toc.ncx"] = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        '  <head><meta name="dtb:uid" content="uid-1"/></head>\n'
        "  <docTitle><text>Book</text></docTitle>\n"
        "  <navMap>\n"
        '    <navPoint id="n1" playOrder="1"><navLabel><text>Capítulo 1 ...... 1</text></navLabel>'
        '<content src="split_000.xhtml#c1"/></navPoint>\n'
        '    <navPoint id="n2" playOrder="2"><navLabel><text>Capítulo 2 ...... 5</text></navLabel>'
        '<content src="split_000.xhtml#c2"/></navPoint>\n'
        '    <navPoint id="n3" playOrder="3"><navLabel><text>Capítulo 3 ...... 9</text></navLabel>'
        '<content src="split_000.xhtml#c3"/></navPoint>\n'
        "  </navMap>\n"
        "</ncx>\n"
    ).encode()

    patched = tmp_path / "multi_anchor_ncx_patched.epub"
    with zipfile.ZipFile(patched, "w") as zf_out:
        zf_out.writestr("mimetype", files["mimetype"], compress_type=zipfile.ZIP_STORED)
        for name, data in files.items():
            if name != "mimetype":
                zf_out.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)

    out_epub = tmp_path / "multi_anchor_fixed.epub"
    report = fix_epub(patched, output_path=out_epub, toc_page="standalone", clean_toc=True)
    assert report.audit_after.is_valid is True

    with zipfile.ZipFile(out_epub, "r") as zf:
        contents = zf.read("OEBPS/contents.xhtml").decode("utf-8")
        assert 'href="split_000.xhtml#c1">Capítulo 1</a>' in contents
        assert 'href="split_000.xhtml#c2">Capítulo 2</a>' in contents
        assert 'href="split_000.xhtml#c3">Capítulo 3</a>' in contents
        assert "......" not in contents


def test_fix_epub_consolidates_continuation_toc_into_existing_contents_xhtml(
    tmp_path: Path,
) -> None:
    """When contents.xhtml already exists and a chapter has continuation TOC lines, update it."""
    from conftest import SyntheticChapter, build_synthetic_epub

    epub_in = build_synthetic_epub(
        tmp_path / "existing_toc_and_continuation.epub",
        chapters=[
            SyntheticChapter(
                filename="contents.xhtml",
                title="Contenido",
                body_html=(
                    '  <h1 id="contents-heading">Contenido</h1>\n'
                    '  <ol class="inline-toc">\n'
                    '    <li><a href="ch1.xhtml">Capítulo 1</a></li>\n'
                    "  </ol>"
                ),
            ),
            SyntheticChapter(
                filename="ch1.xhtml",
                title="Capítulo 1",
                body_html=(
                    "  <h1>Capítulo 1</h1>\n"
                    "  <p>Capítulo 2 ............... 20</p>\n"
                    "  <p>Capítulo 3 ............... 40</p>\n"
                    "  <p>Texto del capítulo uno.</p>"
                ),
            ),
            SyntheticChapter(
                filename="ch2.xhtml",
                title="Capítulo 2",
                body_html="  <h1>Capítulo 2</h1><p>Texto dos.</p>",
            ),
            SyntheticChapter(
                filename="ch3.xhtml",
                title="Capítulo 3",
                body_html="  <h1>Capítulo 3</h1><p>Texto tres.</p>",
            ),
        ],
        language="es",
    )

    out_epub = tmp_path / "consolidated.epub"
    report = fix_epub(epub_in, output_path=out_epub, toc_page="standalone")
    assert report.audit_after.is_valid is True

    with zipfile.ZipFile(out_epub, "r") as zf:
        names = set(zf.namelist())
        assert "OEBPS/contents.xhtml" in names
        assert not any("contents_1" in n for n in names)
        contents = zf.read("OEBPS/contents.xhtml").decode("utf-8")
        assert 'href="ch1.xhtml">Capítulo 1</a>' in contents
        assert 'href="ch2.xhtml">Capítulo 2</a>' in contents
        assert 'href="ch3.xhtml">Capítulo 3</a>' in contents
        ch1 = zf.read("OEBPS/ch1.xhtml").decode("utf-8")
        assert "..............." not in ch1
        assert "Texto del capítulo uno." in ch1


def test_fix_epub_standalone_toc_falls_back_when_printed_toc_has_zero_links(
    tmp_path: Path,
) -> None:
    """When an extracted printed TOC yields 0 valid links, fall back to clickable real chapters."""
    from conftest import SyntheticChapter, build_synthetic_epub

    epub_in = build_synthetic_epub(
        tmp_path / "unlinked_printed_toc.epub",
        chapters=[
            SyntheticChapter(
                filename="front.xhtml",
                title="Índice",
                body_html=(
                    "  <p>Índice</p>\n"
                    "  <p>Unmatched Entry Alpha ....... 5</p>\n"
                    "  <p>Unmatched Entry Beta ........ 19</p>\n"
                    "  <p>Unmatched Entry Gamma ....... 33</p>"
                ),
            ),
            SyntheticChapter(
                filename="ch1.xhtml",
                title="Capítulo 1: Inicio",
                body_html="  <h1>Capítulo 1: Inicio</h1><p>Uno.</p>",
            ),
            SyntheticChapter(
                filename="ch2.xhtml",
                title="Capítulo 2: Desarrollo",
                body_html="  <h1>Capítulo 2: Desarrollo</h1><p>Dos.</p>",
            ),
        ],
        language="es",
    )

    out_epub = tmp_path / "fallback_toc.epub"
    report = fix_epub(epub_in, output_path=out_epub, toc_page="standalone")
    assert report.audit_after.is_valid is True

    with zipfile.ZipFile(out_epub, "r") as zf:
        contents = zf.read("OEBPS/contents.xhtml").decode("utf-8")
        assert 'href="ch1.xhtml"' in contents
        assert 'href="ch2.xhtml"' in contents
        assert "Unmatched Entry Alpha" not in contents
