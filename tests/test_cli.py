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
    assert __version__ == "0.1.0"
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
    """CLI --help renders usage information with Phase 2 commands."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command_name in ("inspect", "audit", "fix", "compress"):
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
