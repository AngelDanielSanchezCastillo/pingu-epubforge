"""Command-line interface for pingu-epubforge."""

from __future__ import annotations

from typing import Annotated

import typer

from pingu_epubforge.__version__ import __version__

app = typer.Typer(
    name="pingu-epubforge",
    help="Inspect, repair, compress, clean, and build standards-compliant EPUB files.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    """Print the installed package version and exit."""
    if value:
        typer.echo(f"pingu-epubforge {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show the pingu-epubforge version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Root CLI callback for pingu-epubforge."""
    _ = version


@app.command()
def version() -> None:
    """Print the installed pingu-epubforge version."""
    typer.echo(f"pingu-epubforge {__version__}")


if __name__ == "__main__":
    app()
