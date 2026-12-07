"""Tests for package metadata and the Typer CLI commands."""

from __future__ import annotations

import json
from importlib.metadata import version as pkg_version
from pathlib import Path

from typer.testing import CliRunner

import pingu_epubforge
from pingu_epubforge.__version__ import __version__
from pingu_epubforge.cli import app

runner = CliRunner()


def test_version_single_source_of_truth() -> None:
    """Package __version__ matches installed distribution metadata."""
    assert __version__ == "0.3.0"
    assert pingu_epubforge.__version__ == __version__
    assert pkg_version("pingu-epubforge") == __version__


def test_cli_version_flag() -> None:
    """CLI --version prints the package version and exits cleanly."""
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert f"pingu-epubforge {__version__}" in result.stdout


def test_cli_version_command() -> None:
    """CLI version subcommand prints the package version and exits cleanly."""
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert f"pingu-epubforge {__version__}" in result.stdout


def test_cli_help() -> None:
    """CLI --help renders usage information with all core commands."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command_name in (
        "inspect",
        "audit",
        "fix",
        "compress",
        "clean",
        "forge",
        "metadata",
        "pdf2epub",
    ):
        assert command_name in result.stdout


def test_cli_inspect_valid_and_broken_json(
    valid_epub: Path,
    epub_with_kindle_issues: Path,
) -> None:
    """inspect returns exit 0 on valid EPUBs and exit 1 with JSON details on broken EPUBs."""
    ok = runner.invoke(app, ["inspect", str(valid_epub), "--json"])
    assert ok.exit_code == 0
    payload = json.loads(ok.stdout)
    assert payload["is_valid"] is True
    assert payload["error_count"] == 0

    bad = runner.invoke(app, ["audit", str(epub_with_kindle_issues), "--json"])
    assert bad.exit_code == 1
    bad_payload = json.loads(bad.stdout)
    assert bad_payload["is_valid"] is False
    assert bad_payload["error_count"] > 0


def test_cli_fix_repairs_broken_epub(epub_with_kindle_issues: Path, tmp_path: Path) -> None:
    """fix --clean-toc repairs Kindle issues and exits 0."""
    out_epub = tmp_path / "cli_fixed.epub"
    result = runner.invoke(
        app,
        ["fix", str(epub_with_kindle_issues), "-o", str(out_epub), "--clean-toc", "--json"],
    )
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["errors_before"] > 0
    assert data["errors_after"] == 0
    assert out_epub.is_file()


def test_cli_compress_runs_and_reports_json(
    epub_with_large_pngs: Path,
    tmp_path: Path,
) -> None:
    """compress writes an optimized EPUB and returns a valid JSON report."""
    out_epub = tmp_path / "cli_compressed.epub"
    result = runner.invoke(
        app,
        ["compress", str(epub_with_large_pngs), "-o", str(out_epub), "--quality", "80", "--json"],
    )
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["audit_after"]["is_valid"] is True
    assert out_epub.is_file()


def test_cli_rich_terminal_outputs(
    valid_epub: Path,
    epub_with_kindle_issues: Path,
    epub_with_repeated_images: Path,
    tmp_path: Path,
) -> None:
    """Rich terminal rendering works cleanly across inspect, fix, and compress."""
    inspect_ok = runner.invoke(app, ["inspect", str(valid_epub)])
    assert inspect_ok.exit_code == 0
    assert "EPUB Audit Summary" in inspect_ok.stdout

    inspect_dups = runner.invoke(app, ["inspect", str(epub_with_repeated_images)])
    assert inspect_dups.exit_code == 0
    assert "Repeated / Duplicate Images" in inspect_dups.stdout

    inspect_bad = runner.invoke(app, ["inspect", str(epub_with_kindle_issues)])
    assert inspect_bad.exit_code == 1
    assert "Detected Issues" in inspect_bad.stdout

    fix_res = runner.invoke(
        app,
        ["fix", str(epub_with_kindle_issues), "-o", str(tmp_path / "rich_fixed.epub")],
    )
    assert fix_res.exit_code == 0
    assert "EPUB Repair Summary" in fix_res.stdout

    comp_res = runner.invoke(
        app,
        ["compress", str(valid_epub), "-o", str(tmp_path / "rich_comp.epub"), "--max-mb", "5"],
    )
    assert comp_res.exit_code == 0
    assert "EPUB Compression Summary" in comp_res.stdout


def test_cli_clean_dry_run_and_apply(
    epub_with_repeated_images: Path,
    tmp_path: Path,
) -> None:
    """clean supports --dry-run preview and actual anchor-preserving cleanup via CLI."""
    dry = runner.invoke(app, ["clean", str(epub_with_repeated_images), "--dry-run"])
    assert dry.exit_code == 0
    assert "EPUB Clean Summary" in dry.stdout
    assert "Repeated Image Candidates" in dry.stdout

    out_epub = tmp_path / "cli_cleaned.epub"
    applied = runner.invoke(
        app,
        ["clean", str(epub_with_repeated_images), "-o", str(out_epub), "--json"],
    )
    assert applied.exit_code == 0
    data = json.loads(applied.stdout)
    assert data["dry_run"] is False
    assert len(data["removed_image_files"]) == 6
    assert len(data["migrated_anchors"]) == 6
    assert data["audit_after"]["is_valid"] is True
    assert out_epub.is_file()


def test_cli_forge_combined_command(
    epub_with_repeated_images: Path,
    tmp_path: Path,
) -> None:
    """forge executes clean + fix + compress in one command with Rich and JSON output."""
    out_rich = tmp_path / "cli_forged_rich.epub"
    res_rich = runner.invoke(
        app,
        [
            "forge",
            str(epub_with_repeated_images),
            "-o",
            str(out_rich),
            "--max-mb",
            "45",
            "--clean-repeated",
            "--fix-kindle",
        ],
    )
    assert res_rich.exit_code == 0
    assert "EPUB Forge Summary" in res_rich.stdout
    assert out_rich.is_file()

    out_json = tmp_path / "cli_forged.epub"
    res_json = runner.invoke(
        app,
        [
            "forge",
            str(epub_with_repeated_images),
            "-o",
            str(out_json),
            "--max-mb",
            "45",
            "--clean-repeated",
            "--fix-kindle",
            "--json",
        ],
    )
    assert res_json.exit_code == 0
    payload = json.loads(res_json.stdout)
    assert payload["audit_after"]["is_valid"] is True
    assert payload["clean_report"] is not None
    assert payload["fix_report"] is not None
    assert payload["compress_report"] is not None


def test_cli_error_exit_codes(valid_epub: Path, tmp_path: Path) -> None:
    """Missing input files and mutually exclusive flags exit with code 2 cleanly."""
    missing = tmp_path / "missing.epub"
    for cmd in ("inspect", "fix", "compress", "clean", "forge"):
        res = runner.invoke(app, [cmd, str(missing)])
        assert res.exit_code == 2

    conflict_out = tmp_path / "conflict.epub"
    for cmd in ("fix", "compress", "clean", "forge"):
        res = runner.invoke(app, [cmd, str(valid_epub), "-o", str(conflict_out), "--in-place"])
        assert res.exit_code == 2

    missing_pdf = tmp_path / "missing.pdf"
    res_pdf = runner.invoke(app, ["pdf2epub", str(missing_pdf)])
    assert res_pdf.exit_code == 2


def test_cli_pdf2epub_rich_and_json(synthetic_novel_pdf: Path, tmp_path: Path) -> None:
    """pdf2epub converts a synthetic PDF via CLI in both Rich and JSON modes."""
    out_rich = tmp_path / "cli_novel.epub"
    res_rich = runner.invoke(
        app,
        ["pdf2epub", str(synthetic_novel_pdf), "-o", str(out_rich), "--lang", "en"],
    )
    assert res_rich.exit_code == 0
    assert "PDF to EPUB Summary" in res_rich.stdout
    assert out_rich.is_file()

    out_json = tmp_path / "cli_novel_json.epub"
    res_json = runner.invoke(
        app,
        ["pdf2epub", str(synthetic_novel_pdf), "-o", str(out_json), "--json"],
    )
    assert res_json.exit_code == 0
    payload = json.loads(res_json.stdout)
    assert payload["chapter_count"] == 2
    assert payload["illustrations_kept"] == 1
    assert payload["audit_after"]["is_valid"] is True


def test_cli_metadata_read_and_update(valid_epub: Path, tmp_path: Path) -> None:
    """metadata CLI reads without modifying and updates selected fields non-destructively."""
    res_read = runner.invoke(app, ["metadata", str(valid_epub)])
    assert res_read.exit_code == 0
    assert "Sample Synthetic Book" in res_read.stdout

    res_json = runner.invoke(app, ["metadata", str(valid_epub), "--json"])
    assert res_json.exit_code == 0
    assert json.loads(res_json.stdout)["title"] == "Sample Synthetic Book"

    out_meta = tmp_path / "cli_meta.epub"
    res_upd = runner.invoke(
        app,
        [
            "metadata",
            str(valid_epub),
            "-o",
            str(out_meta),
            "--title",
            "CLI Updated Title",
            "--series",
            "CLI Series",
            "--series-index",
            "1",
            "--json",
        ],
    )
    assert res_upd.exit_code == 0
    data = json.loads(res_upd.stdout)
    assert data["metadata_after"]["title"] == "CLI Updated Title"
    assert data["metadata_after"]["author"] == "Example Author"
    assert data["metadata_after"]["series"] == "CLI Series"
    assert data["audit_after"]["is_valid"] is True


def test_cli_rebuild_inline_toc_flags(synthetic_novel_pdf: Path, tmp_path: Path) -> None:
    """CLI accepts --toc-page, --toc-title, --title-page, and --tracking across commands."""
    out_epub = tmp_path / "cli_no_inline_toc.epub"
    res = runner.invoke(
        app,
        [
            "pdf2epub",
            str(synthetic_novel_pdf),
            "-o",
            str(out_epub),
            "--toc-page",
            "none",
            "--no-title-page",
            "--tracking",
            "keep",
            "--json",
        ],
    )
    assert res.exit_code == 0
    payload = json.loads(res.stdout)
    assert payload["has_title_page"] is False
    assert payload["toc_page_source"] == "none"
    assert payload["inline_toc_blocks_rebuilt"] == 0
    assert payload["audit_after"]["is_valid"] is True

    # Rich output shows helpful --toc-title tip when fallback title was used
    out_rich = tmp_path / "cli_toc_tip.epub"
    res_tip = runner.invoke(
        app,
        [
            "pdf2epub",
            str(synthetic_novel_pdf),
            "-o",
            str(out_rich),
            "--lang",
            "es",
            "--tracking",
            "plain",
        ],
    )
    assert res_tip.exit_code == 0
    assert "--toc-title" in res_tip.stdout

    out_fixed = tmp_path / "cli_fixed_frontmatter.epub"
    res_fix = runner.invoke(
        app,
        [
            "fix",
            str(out_epub),
            "-o",
            str(out_fixed),
            "--toc-page",
            "standalone",
            "--toc-title",
            "Índice",
            "--title-page",
            "--json",
        ],
    )
    assert res_fix.exit_code == 0
    fix_payload = json.loads(res_fix.stdout)
    assert fix_payload["toc_page_title"] == "Índice"
    assert fix_payload["toc_title_fallback_used"] is False
    assert fix_payload["audit_after"]["is_valid"] is True


def test_cli_forge_presets_and_overrides(
    epub_with_repeated_images: Path,
    tmp_path: Path,
) -> None:
    """forge CLI supports --preset (standard/kindle/pingu) and explicit flag overrides."""
    out_pingu = tmp_path / "cli_preset_pingu.epub"
    res_rich = runner.invoke(
        app,
        ["forge", str(epub_with_repeated_images), "-o", str(out_pingu), "--preset", "pingu"],
    )
    assert res_rich.exit_code == 0
    assert "Preset: pingu" in res_rich.stdout
    assert out_pingu.is_file()

    out_override = tmp_path / "cli_preset_override.epub"
    res_override = runner.invoke(
        app,
        [
            "forge",
            str(epub_with_repeated_images),
            "-o",
            str(out_override),
            "--preset",
            "pingu",
            "--no-compress",
            "--rotate-landscape",
            "none",
            "--lang",
            "es",
            "--json",
        ],
    )
    assert res_override.exit_code == 0
    payload = json.loads(res_override.stdout)
    assert payload["preset"] == "pingu"
    assert payload["compress_report"] is None
    assert payload["clean_report"] is not None
    assert payload["fix_report"]["toc_page_title"] == "Contenido"
    assert payload["audit_after"]["is_valid"] is True


def test_cli_v030_flags_clean_text_headers_outline_and_cover_render(
    synthetic_novel_pdf: Path,
    valid_epub: Path,
    tmp_path: Path,
) -> None:
    """CLI exposes v0.3.0 flags (--clean-text-headers, --outline-depth, --cover-render-page)."""
    res_clean = runner.invoke(
        app,
        ["clean", str(valid_epub), "--dry-run", "--clean-text-headers", "--json"],
    )
    assert res_clean.exit_code == 0
    clean_data = json.loads(res_clean.stdout)
    assert "text_candidates" in clean_data
    assert "removed_text_nodes" in clean_data

    out_pdf = tmp_path / "cli_v030.epub"
    res_pdf = runner.invoke(
        app,
        [
            "pdf2epub",
            str(synthetic_novel_pdf),
            "-o",
            str(out_pdf),
            "--cover-render-page",
            "1",
            "--outline-depth",
            "0",
            "--clean-headers-footers",
            "--json",
        ],
    )
    assert res_pdf.exit_code == 0
    pdf_data = json.loads(res_pdf.stdout)
    assert pdf_data["has_cover"] is True
    assert pdf_data["cover_source"] == "rendered_page"
    assert pdf_data["outline_chapters_used"] == 0
    assert "warnings" in pdf_data
    assert pdf_data["audit_after"]["is_valid"] is True
