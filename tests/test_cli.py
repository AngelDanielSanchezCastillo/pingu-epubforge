"""Phase 1 tests for package metadata and the base Typer CLI."""

from __future__ import annotations

from importlib.metadata import version as pkg_version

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
    """CLI --help renders usage information."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "EPUB" in result.stdout
