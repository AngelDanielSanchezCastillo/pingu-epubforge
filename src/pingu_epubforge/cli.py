"""Command-line interface for pingu-epubforge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from pingu_epubforge.__version__ import __version__
from pingu_epubforge.core.cover_utils import DEFAULT_COVER_SIZE
from pingu_epubforge.core.models import (
    AuditReport,
    CleanReport,
    CompressionReport,
    EpubMetadata,
    FixReport,
    ForgePreset,
    ForgeReport,
    LandscapeRotateMode,
    MetadataReport,
    PdfConvertReport,
    Severity,
    TableMode,
    TocPageMode,
    TrackingMode,
)
from pingu_epubforge.tools.auditor import audit_epub
from pingu_epubforge.tools.cleaner import clean_epub
from pingu_epubforge.tools.compressor import compress_epub
from pingu_epubforge.tools.forge import forge_epub
from pingu_epubforge.tools.kindle_fixer import fix_epub
from pingu_epubforge.tools.metadata import read_epub_metadata, update_epub_metadata
from pingu_epubforge.tools.pdf_converter import pdf_to_epub

app = typer.Typer(
    name="pingu-epubforge",
    help="Inspect, repair, compress, clean, and build standards-compliant EPUB files.",
    no_args_is_help=True,
    add_completion=False,
)

console = Console()


def _format_bytes(size_bytes: int) -> str:
    """Format byte counts into a concise human-readable string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    kb = size_bytes / 1024
    if kb < 1024:
        return f"{kb:.1f} KB"
    mb = kb / 1024
    return f"{mb:.2f} MB"


def _render_audit_report(report: AuditReport) -> None:
    """Render an AuditReport as Rich panels and tables."""
    status = "[bold green]PASS[/bold green]" if report.is_valid else "[bold red]FAIL[/bold red]"
    summary_lines = [
        f"[bold]File:[/bold] {report.epub_path}",
        f"[bold]Status:[/bold] {status}  "
        f"(Errors: {len(report.errors)}, Warnings: {len(report.warnings)}, "
        f"Info: {len(report.infos)})",
        f"[bold]Title:[/bold] {report.title or 'N/A'}  |  "
        f"[bold]Author:[/bold] {report.author or 'N/A'}  |  "
        f"[bold]Lang:[/bold] {report.language or 'N/A'}",
        f"[bold]Size:[/bold] {_format_bytes(report.media.total_archive_bytes)}  |  "
        f"[bold]Files:[/bold] {report.media.file_count}  |  "
        f"[bold]Images:[/bold] {report.media.image_count} "
        f"(PNG: {report.media.png_count}, JPEG: {report.media.jpeg_count}, "
        f"Other: {report.media.other_image_count})",
    ]
    console.print(Panel("\n".join(summary_lines), title="EPUB Audit Summary", expand=False))

    if report.issues:
        table = Table(title="Detected Issues", show_lines=False)
        table.add_column("Severity", style="bold")
        table.add_column("Code")
        table.add_column("Location")
        table.add_column("Message")
        for issue in report.issues:
            sev_style = {
                Severity.ERROR: "[red]ERROR[/red]",
                Severity.WARNING: "[yellow]WARN[/yellow]",
                Severity.INFO: "[cyan]INFO[/cyan]",
            }[issue.severity]
            table.add_row(sev_style, issue.code, issue.location or "-", issue.message)
        console.print(table)
    else:
        console.print("[green]No structural or Kindle-compatibility issues found.[/green]")

    if report.media.duplicate_groups:
        dup_table = Table(title="Repeated / Duplicate Images", show_lines=False)
        dup_table.add_column("SHA-256 (short)")
        dup_table.add_column("Copies", justify="right")
        dup_table.add_column("Refs", justify="right")
        dup_table.add_column("Dimensions")
        dup_table.add_column("Total Size", justify="right")
        for group in report.media.duplicate_groups:
            dims = f"{group.width}x{group.height}" if group.width and group.height else "unknown"
            dup_table.add_row(
                group.sha256[:12],
                str(group.copy_count),
                str(group.total_references),
                dims,
                _format_bytes(group.total_size_bytes),
            )
        console.print(dup_table)


def _render_fix_report(report: FixReport) -> None:
    """Render a FixReport summary using Rich."""
    status = (
        "[bold green]VALID[/bold green]"
        if report.audit_after.is_valid
        else "[bold red]ERRORS REMAIN[/bold red]"
    )
    lines = [
        f"[bold]Input:[/bold] {report.input_path}",
        f"[bold]Output:[/bold] {report.output_path}",
        f"[bold]Actions applied:[/bold] {len(report.actions)}",
        f"[bold]Errors:[/bold] {len(report.audit_before.errors)} -> "
        f"{len(report.audit_after.errors)}  |  "
        f"[bold]Warnings:[/bold] {len(report.audit_before.warnings)} -> "
        f"{len(report.audit_after.warnings)}",
        f"[bold]Post-fix Audit:[/bold] {status}",
    ]
    console.print(Panel("\n".join(lines), title="EPUB Repair Summary", expand=False))

    if report.actions:
        table = Table(title="Applied Repairs")
        table.add_column("Kind", style="cyan")
        table.add_column("Description")
        for action in report.actions:
            table.add_row(action.kind, action.description)
        console.print(table)
    if report.toc_title_fallback_used and report.toc_page_title:
        console.print(
            f"[dim]Tip: No printed TOC heading found; used '{report.toc_page_title}'. "
            'Override anytime with --toc-title "Índice" (or any custom title).[/dim]'
        )


def _render_compression_report(report: CompressionReport) -> None:
    """Render a CompressionReport summary using Rich."""
    target_line = ""
    if report.target_mb is not None:
        state = "[green]MET[/green]" if report.target_met else "[yellow]NOT MET[/yellow]"
        target_line = f"\n[bold]Target ({report.target_mb:.2f} MB):[/bold] {state}"

    lines = (
        f"[bold]Input:[/bold] {report.input_path}\n"
        f"[bold]Output:[/bold] {report.output_path}\n"
        f"[bold]Size:[/bold] {_format_bytes(report.original_epub_bytes)} -> "
        f"{_format_bytes(report.final_epub_bytes)} "
        f"(saved {_format_bytes(report.saved_bytes)}, {report.saved_percent:.1f}%)\n"
        f"[bold]Images:[/bold] {report.converted_count} PNG->JPEG, "
        f"{report.recompressed_count} recompressed, {report.skipped_count} skipped\n"
        f"[bold]Settings used:[/bold] quality={report.quality_used}, "
        f"max_dim={report.max_dimension_used or 'none'}"
        f"{target_line}\n"
        f"[bold]Post-audit valid:[/bold] {'yes' if report.audit_after.is_valid else 'no'}"
    )
    console.print(Panel(lines, title="EPUB Compression Summary", expand=False))


def _render_clean_report(report: CleanReport) -> None:
    """Render a CleanReport summary and candidate table using Rich."""
    mode = "[bold yellow]DRY RUN (no files written)[/bold yellow]" if report.dry_run else "APPLIED"
    audit_line = ""
    if report.audit_after is not None:
        valid_str = (
            "[bold green]PASS[/bold green]"
            if report.audit_after.is_valid
            else "[bold red]FAIL[/bold red]"
        )
        audit_line = f"\n[bold]Post-audit:[/bold] {valid_str}"

    lines = (
        f"[bold]Input:[/bold] {report.input_path}\n"
        f"[bold]Output:[/bold] {report.output_path or '(none)'}  |  [bold]Mode:[/bold] {mode}\n"
        f"[bold]Removed files:[/bold] {len(report.removed_image_files)}  |  "
        f"[bold]Removed <img> tags:[/bold] {report.removed_img_tags}  |  "
        f"[bold]Empty wrappers cleaned:[/bold] {report.removed_empty_wrappers}\n"
        f"[bold]Text headers/pages removed:[/bold] {report.removed_text_nodes}  |  "
        f"[bold]Anchors preserved:[/bold] {len(report.migrated_anchors)}  |  "
        f"[bold]TOC labels cleaned:[/bold] {report.cleaned_toc_labels}  |  "
        f"[bold]Payload removed:[/bold] {_format_bytes(report.bytes_removed)}"
        f"{audit_line}"
    )
    console.print(Panel(lines, title="EPUB Clean Summary", expand=False))

    if report.candidates:
        table = Table(title="Repeated Image Candidates")
        table.add_column("SHA-256 (short)")
        table.add_column("Copies", justify="right")
        table.add_column("Refs", justify="right")
        table.add_column("Dimensions")
        table.add_column("Total Size", justify="right")
        table.add_column("Action")
        for cand in report.candidates:
            dims = f"{cand.width}x{cand.height}" if cand.width and cand.height else "unknown"
            action = (
                "[red]REMOVE[/red]"
                if cand.selected
                else f"[dim]SKIP ({cand.skip_reason or 'filtered'})[/dim]"
            )
            table.add_row(
                cand.sha256[:12],
                str(cand.copy_count),
                str(cand.total_references),
                dims,
                _format_bytes(cand.total_size_bytes),
                action,
            )
        console.print(table)
    elif not report.text_candidates:
        console.print(
            f"[green]No repeated images found meeting threshold (min_repeats={report.min_repeats})."
            "[/green]"
        )

    if report.text_candidates:
        txt_table = Table(title="Repeated Text Header / Page-Number Candidates")
        txt_table.add_column("Kind")
        txt_table.add_column("Sample")
        txt_table.add_column("Occurrences", justify="right")
        txt_table.add_column("Files", justify="right")
        txt_table.add_column("Action")
        for tcand in report.text_candidates:
            action = (
                "[red]REMOVE[/red]"
                if tcand.selected
                else f"[dim]SKIP ({tcand.skip_reason or 'filtered'})[/dim]"
            )
            txt_table.add_row(
                tcand.kind,
                tcand.sample_text[:60],
                str(tcand.occurrences),
                str(tcand.files_affected),
                action,
            )
        console.print(txt_table)


def _render_forge_report(report: ForgeReport) -> None:
    """Render a combined ForgeReport summary using Rich."""
    stages: list[str] = []
    if report.clean_report is not None:
        text_part = (
            f", {report.clean_report.removed_text_nodes} text headers/pages"
            if report.clean_report.removed_text_nodes
            else ""
        )
        stages.append(
            f"clean ({len(report.clean_report.removed_image_files)} files{text_part}, "
            f"{len(report.clean_report.migrated_anchors)} anchors preserved)"
        )
    if report.fix_report is not None:
        stages.append(f"fix ({len(report.fix_report.actions)} actions)")
    if report.compress_report is not None:
        stages.append(
            f"compress ({report.compress_report.converted_count} PNG->JPG, "
            f"q={report.compress_report.quality_used})"
        )
    stages_text = ", ".join(stages) if stages else "repack"
    status = (
        "[bold green]VALID[/bold green]"
        if report.audit_after.is_valid
        else "[bold red]ERRORS REMAIN[/bold red]"
    )
    preset_line = f"[bold]Preset:[/bold] {report.preset}\n" if report.preset != "none" else ""
    lines = (
        f"[bold]Input:[/bold] {report.input_path}\n"
        f"[bold]Output:[/bold] {report.output_path}\n"
        f"{preset_line}"
        f"[bold]Stages:[/bold] {stages_text}\n"
        f"[bold]Size:[/bold] {_format_bytes(report.original_epub_bytes)} -> "
        f"{_format_bytes(report.final_epub_bytes)} "
        f"(saved {_format_bytes(report.saved_bytes)}, {report.saved_percent:.1f}%)\n"
        f"[bold]Post-audit:[/bold] {status} "
        f"(Errors: {len(report.audit_after.errors)}, Warnings: {len(report.audit_after.warnings)})"
    )
    console.print(Panel(lines, title="EPUB Forge Summary", expand=False))
    if (
        report.fix_report is not None
        and report.fix_report.toc_title_fallback_used
        and report.fix_report.toc_page_title
    ):
        console.print(
            f"[dim]Tip: No printed TOC heading found; used '{report.fix_report.toc_page_title}'. "
            'Override anytime with --toc-title "Índice" (or any custom title).[/dim]'
        )


def _render_pdf_convert_report(report: PdfConvertReport) -> None:
    """Render a PdfConvertReport summary using Rich."""
    status = (
        "[bold green]VALID[/bold green]"
        if report.audit_after.is_valid
        else "[bold red]ERRORS REMAIN[/bold red]"
    )
    cover_line = (
        f"yes ({report.cover_dimensions[0]}x{report.cover_dimensions[1]}, {report.cover_source})"
        if report.has_cover and report.cover_dimensions
        else (f"yes ({report.cover_source})" if report.has_cover else "no")
    )
    outline_note = (
        f", {report.outline_chapters_used} from PDF outline" if report.outline_chapters_used else ""
    )
    headers_note = (
        f"  |  [bold]Headers/footers stripped:[/bold] {report.headers_footers_removed}"
        if report.headers_footers_removed
        else ""
    )
    frontmatter_parts: list[str] = []
    if report.has_title_page:
        frontmatter_parts.append("titlepage.xhtml")
    if report.toc_page_source != "none":
        toc_label = report.toc_page_title or "TOC"
        frontmatter_parts.append(
            f"{toc_label} ({report.toc_page_source}, {report.inline_toc_entries_linked} links)"
        )
    frontmatter_line = (
        f"\n[bold]Front matter:[/bold] {', '.join(frontmatter_parts)}" if frontmatter_parts else ""
    )
    tables_note = (
        f", {report.tables_rasterized} tables rasterized" if report.tables_rasterized else ""
    )
    lines = (
        f"[bold]Input PDF:[/bold] {report.input_path} ({report.page_count} pages)\n"
        f"[bold]Output EPUB:[/bold] {report.output_path} ({_format_bytes(report.output_bytes)})\n"
        f"[bold]Metadata:[/bold] {report.title} — {report.author} ({report.language})\n"
        f"[bold]Cover:[/bold] {cover_line}  |  "
        f"[bold]Structure:[/bold] {report.chapter_count} chapters{outline_note}, "
        f"{report.paragraph_count} paragraphs{headers_note}\n"
        f"[bold]Images:[/bold] {report.illustrations_kept} illustrations kept{tables_note}, "
        f"{report.images_discarded_repeated} repeated discarded, "
        f"{report.images_discarded_small} tiny discarded"
        f"{frontmatter_line}\n"
        f"[bold]Post-audit:[/bold] {status}"
    )
    console.print(Panel(lines, title="PDF to EPUB Summary", expand=False))
    for warn in report.warnings:
        console.print(f"[yellow]Warning:[/yellow] {warn}")
    if report.toc_title_fallback_used and report.toc_page_title:
        console.print(
            f"[dim]Tip: No printed TOC heading found; used '{report.toc_page_title}'. "
            'Override anytime with --toc-title "Índice" (or any custom title).[/dim]'
        )


def _render_metadata_table(meta: EpubMetadata, *, title: str = "EPUB Metadata") -> None:
    """Render an EpubMetadata record as a clean Rich table."""
    table = Table(title=title, show_header=True)
    table.add_column("Field", style="bold cyan")
    table.add_column("Value")
    table.add_row("Title", meta.title or "-")
    table.add_row("Author", meta.author or "-")
    table.add_row("Language", meta.language or "-")
    table.add_row("Publisher", meta.publisher or "-")
    table.add_row("Date", meta.date or "-")
    table.add_row("Series", meta.series or "-")
    table.add_row("Series Index", meta.series_index or "-")
    table.add_row("Subjects", ", ".join(meta.subjects) if meta.subjects else "-")
    table.add_row("Identifier", meta.identifier or "-")
    table.add_row("Description", meta.description or "-")
    console.print(table)


def _render_metadata_report(report: MetadataReport) -> None:
    """Render a MetadataReport summary and updated table."""
    status = (
        "[bold green]VALID[/bold green]"
        if report.audit_after is not None and report.audit_after.is_valid
        else "[bold red]ERRORS REMAIN[/bold red]"
    )
    fields = ", ".join(report.updated_fields) if report.updated_fields else "none"
    lines = (
        f"[bold]Input:[/bold] {report.input_path}\n"
        f"[bold]Output:[/bold] {report.output_path}\n"
        f"[bold]Updated fields:[/bold] {fields}\n"
        f"[bold]Post-audit:[/bold] {status}"
    )
    console.print(Panel(lines, title="EPUB Metadata Updated", expand=False))
    _render_metadata_table(report.metadata_after, title="Current Metadata")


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


def _run_inspect(epub: Path, as_json: bool) -> None:
    """Shared implementation for ``inspect`` and ``audit`` commands."""
    if not epub.is_file():
        console.print(f"[red]File not found:[/red] {epub}")
        raise typer.Exit(code=2)

    report = audit_epub(epub)
    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        _render_audit_report(report)

    if not report.is_valid:
        raise typer.Exit(code=1)


@app.command("inspect")
def inspect_cmd(
    epub: Annotated[Path, typer.Argument(help="Path to the EPUB file to inspect.")],
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the full audit report as JSON."),
    ] = False,
) -> None:
    """Inspect an EPUB archive for structural and Kindle-compatibility issues."""
    _run_inspect(epub, as_json=as_json)


@app.command("audit")
def audit_cmd(
    epub: Annotated[Path, typer.Argument(help="Path to the EPUB file to audit.")],
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the full audit report as JSON."),
    ] = False,
) -> None:
    """Alias for ``inspect``: audit an EPUB archive for compatibility issues."""
    _run_inspect(epub, as_json=as_json)


@app.command("fix")
def fix_cmd(
    epub: Annotated[Path, typer.Argument(help="Path to the EPUB file to repair.")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination EPUB path (defaults to <name>.fixed.epub).",
        ),
    ] = None,
    in_place: Annotated[
        bool,
        typer.Option(
            "--in-place",
            help="Atomically overwrite the input EPUB file instead of writing a new file.",
        ),
    ] = False,
    clean_toc: Annotated[
        bool,
        typer.Option(
            "--clean-toc",
            help="Strip trailing printed-PDF dot leaders and page numbers from TOC labels.",
        ),
    ] = False,
    cover_size: Annotated[
        str,
        typer.Option(
            "--cover-size",
            help="Cover size/ratio ('1600x2560', 'kindle', 'apple', 'WxH', or 'keep').",
        ),
    ] = DEFAULT_COVER_SIZE,
    cover_image: Annotated[
        Path | None,
        typer.Option(
            "--cover-image",
            help="Optional external image (JPG/PNG/WebP/TIFF/BMP) to set as the EPUB cover.",
        ),
    ] = None,
    fit_illustrations: Annotated[
        bool,
        typer.Option(
            "--fit-illustrations/--no-fit-illustrations",
            help=(
                "Crop portrait illustrations to the 3:4 e-reader screen ratio (1500x2000, "
                "separate from --cover-size); default preserves original aspect ratio uncropped."
            ),
        ),
    ] = False,
    rotate_landscape: Annotated[
        LandscapeRotateMode,
        typer.Option(
            "--rotate-landscape",
            case_sensitive=False,
            help=(
                "Optionally rotate horizontal/landscape interior illustrations 90 deg for "
                "full-screen Kindle/Kobo viewing: 'none' (default), 'ccw' (counter-clockwise, "
                "top on left), or 'cw' (clockwise, top on right). Never rotates the cover."
            ),
        ),
    ] = LandscapeRotateMode.NONE,
    normalize_layout: Annotated[
        bool,
        typer.Option(
            "--normalize-layout",
            help=(
                "Fix Word/Calibre CSS-table dialogue indents, excessive left block margins, "
                "and double line-height."
            ),
        ),
    ] = False,
    toc_page: Annotated[
        TocPageMode,
        typer.Option(
            "--toc-page",
            case_sensitive=False,
            help=(
                "HTML TOC page handling: 'none' leaves chapters untouched (default), "
                "'standalone' extracts broken printed TOC or generates contents.xhtml, "
                "'inline' rebuilds broken printed TOC paragraphs in place."
            ),
        ),
    ] = TocPageMode.NONE,
    toc_title: Annotated[
        str | None,
        typer.Option(
            "--toc-title",
            help="Custom heading for the HTML TOC page (defaults to original heading or language).",
        ),
    ] = None,
    title_page: Annotated[
        bool,
        typer.Option(
            "--title-page/--no-title-page",
            help="Add a centered standalone titlepage.xhtml after the cover if none exists.",
        ),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the repair report as JSON."),
    ] = False,
) -> None:
    """Repair Kindle E999 filename/navigation/encoding issues and re-package cleanly."""
    if not epub.is_file():
        console.print(f"[red]File not found:[/red] {epub}")
        raise typer.Exit(code=2)

    try:
        report = fix_epub(
            epub,
            output_path=output,
            in_place=in_place,
            clean_toc=clean_toc,
            cover_size=cover_size,
            cover_image=cover_image,
            fit_illustrations=fit_illustrations,
            rotate_landscape=rotate_landscape,
            normalize_layout=normalize_layout,
            toc_page=toc_page,
            toc_title=toc_title,
            title_page=title_page,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        _render_fix_report(report)

    if not report.audit_after.is_valid:
        raise typer.Exit(code=1)


@app.command("compress")
def compress_cmd(
    epub: Annotated[Path, typer.Argument(help="Path to the EPUB file to compress.")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination EPUB path (defaults to <name>.compressed.epub).",
        ),
    ] = None,
    in_place: Annotated[
        bool,
        typer.Option(
            "--in-place",
            help="Atomically overwrite the input EPUB file instead of writing a new file.",
        ),
    ] = False,
    quality: Annotated[
        int,
        typer.Option("--quality", "-q", min=1, max=95, help="Initial JPEG quality (1-95)."),
    ] = 82,
    max_width: Annotated[
        int | None,
        typer.Option("--max-width", min=64, help="Optional maximum image width in pixels."),
    ] = None,
    max_height: Annotated[
        int | None,
        typer.Option("--max-height", min=64, help="Optional maximum image height in pixels."),
    ] = None,
    max_mb: Annotated[
        float | None,
        typer.Option("--max-mb", help="Optional target maximum EPUB size in megabytes."),
    ] = None,
    min_quality: Annotated[
        int,
        typer.Option(
            "--min-quality",
            min=1,
            max=95,
            help="Minimum JPEG quality floor for adaptive --max-mb mode.",
        ),
    ] = 65,
    flatten_alpha: Annotated[
        bool,
        typer.Option(
            "--flatten-alpha",
            help="Also convert PNGs with real transparency to JPEG over a white background.",
        ),
    ] = False,
    cover_size: Annotated[
        str,
        typer.Option(
            "--cover-size",
            help="Cover size/ratio ('1600x2560', 'kindle', 'apple', 'WxH', or 'keep').",
        ),
    ] = DEFAULT_COVER_SIZE,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the compression report as JSON."),
    ] = False,
) -> None:
    """Optimize PNG/JPEG images inside an EPUB and optionally target a maximum size."""
    if not epub.is_file():
        console.print(f"[red]File not found:[/red] {epub}")
        raise typer.Exit(code=2)

    try:
        report = compress_epub(
            epub,
            output_path=output,
            in_place=in_place,
            quality=quality,
            max_width=max_width,
            max_height=max_height,
            max_mb=max_mb,
            min_quality=min_quality,
            keep_transparent_png=not flatten_alpha,
            cover_size=cover_size,
        )
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        _render_compression_report(report)

    if not report.audit_after.is_valid:
        raise typer.Exit(code=1)


@app.command("clean")
def clean_cmd(
    epub: Annotated[Path, typer.Argument(help="Path to the EPUB file to clean.")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination EPUB path (defaults to <name>.cleaned.epub).",
        ),
    ] = None,
    in_place: Annotated[
        bool,
        typer.Option(
            "--in-place",
            help="Atomically overwrite the input EPUB file instead of writing a new file.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview repeated image candidates without modifying or writing files.",
        ),
    ] = False,
    min_repeats: Annotated[
        int,
        typer.Option(
            "--min-repeats",
            min=2,
            help="Minimum copy or HTML reference count for repeated image detection.",
        ),
    ] = 5,
    max_area_ratio: Annotated[
        float,
        typer.Option(
            "--max-area-ratio",
            help="Safeguard ratio (0, 1] relative to full-page area to protect illustrations.",
        ),
    ] = 0.5,
    no_area_limit: Annotated[
        bool,
        typer.Option(
            "--no-area-limit",
            help="Disable the max-area-ratio safeguard when cleaning repeated images.",
        ),
    ] = False,
    hashes: Annotated[
        list[str] | None,
        typer.Option(
            "--hash",
            help="Target only repeated image groups matching this SHA-256 prefix (repeatable).",
        ),
    ] = None,
    clean_toc: Annotated[
        bool,
        typer.Option(
            "--clean-toc",
            help="Also strip trailing printed-PDF dot leaders and page numbers in TOC.",
        ),
    ] = False,
    clean_text_headers: Annotated[
        bool,
        typer.Option(
            "--clean-text-headers/--no-clean-text-headers",
            help=(
                "Detect and remove repeated text running headers, footers, and standalone "
                "page numbers while preserving anchors and scene dividers."
            ),
        ),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the clean report as JSON."),
    ] = False,
) -> None:
    """Detect and remove repeated margin/watermark images while preserving chapter anchors."""
    if not epub.is_file():
        console.print(f"[red]File not found:[/red] {epub}")
        raise typer.Exit(code=2)

    effective_ratio: float | None = None if no_area_limit else max_area_ratio
    try:
        report = clean_epub(
            epub,
            output_path=output,
            in_place=in_place,
            dry_run=dry_run,
            min_repeats=min_repeats,
            max_area_ratio=effective_ratio,
            hashes=hashes,
            clean_toc=clean_toc,
            clean_text_headers=clean_text_headers,
        )
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        _render_clean_report(report)

    if report.audit_after is not None and not report.audit_after.is_valid:
        raise typer.Exit(code=1)


@app.command("forge")
def forge_cmd(
    epub: Annotated[Path, typer.Argument(help="Path to the EPUB file to process.")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination EPUB path (defaults to <name>.forged.epub).",
        ),
    ] = None,
    in_place: Annotated[
        bool,
        typer.Option(
            "--in-place",
            help="Atomically overwrite the input EPUB file instead of writing a new file.",
        ),
    ] = False,
    preset: Annotated[
        ForgePreset,
        typer.Option(
            "--preset",
            case_sensitive=False,
            help=(
                "Named standardization preset (explicit flags always override): "
                "'none' (default: only --fix-kindle on), "
                "'standard' (full universal EPUB standardization: clean watermarks, fix, "
                "normalize CSS, title/TOC pages, 1600x2400 cover, compress <=45 MB; no rotation), "
                "'kindle' (same full standardization with 1600x2560 Kindle cover; no rotation), "
                "'pingu' (author's opinionated Kindle preset: everything in 'kindle' PLUS 90 deg "
                "CCW rotation of horizontal interior spreads for full-screen e-reader viewing)."
            ),
        ),
    ] = ForgePreset.NONE,
    clean_repeated: Annotated[
        bool | None,
        typer.Option(
            "--clean-repeated/--no-clean-repeated",
            help="Remove repeated margin/watermark images while preserving anchors.",
        ),
    ] = None,
    clean_text_headers: Annotated[
        bool | None,
        typer.Option(
            "--clean-text-headers/--no-clean-text-headers",
            help=(
                "Remove repeated text running headers, footers, and standalone page numbers "
                "while preserving anchors (enabled by standard/kindle/pingu presets)."
            ),
        ),
    ] = None,
    min_repeats: Annotated[
        int,
        typer.Option("--min-repeats", min=2, help="Threshold for --clean-repeated."),
    ] = 5,
    max_area_ratio: Annotated[
        float,
        typer.Option("--max-area-ratio", help="Illustration safeguard for --clean-repeated."),
    ] = 0.5,
    clean_toc: Annotated[
        bool | None,
        typer.Option(
            "--clean-toc/--no-clean-toc",
            help="Strip trailing dot leaders and page numbers in TOC.",
        ),
    ] = None,
    fix_kindle: Annotated[
        bool | None,
        typer.Option(
            "--fix-kindle/--no-fix-kindle",
            help="Run Kindle structural repairs (ASCII filenames, NCX/links, UTF-8).",
        ),
    ] = None,
    compress: Annotated[
        bool | None,
        typer.Option(
            "--compress/--no-compress",
            help="Run PNG->JPEG image optimization (auto-enabled when --max-mb is set).",
        ),
    ] = None,
    max_mb: Annotated[
        float | None,
        typer.Option("--max-mb", help="Target maximum EPUB size in megabytes (e.g. 45)."),
    ] = None,
    quality: Annotated[
        int,
        typer.Option("--quality", "-q", min=1, max=95, help="Initial JPEG quality."),
    ] = 82,
    min_quality: Annotated[
        int,
        typer.Option("--min-quality", min=1, max=95, help="Minimum JPEG quality floor."),
    ] = 65,
    max_width: Annotated[
        int | None,
        typer.Option("--max-width", min=64, help="Optional maximum image width in pixels."),
    ] = None,
    max_height: Annotated[
        int | None,
        typer.Option("--max-height", min=64, help="Optional maximum image height in pixels."),
    ] = None,
    flatten_alpha: Annotated[
        bool,
        typer.Option("--flatten-alpha", help="Convert transparent PNGs to JPEG over white."),
    ] = False,
    cover_size: Annotated[
        str | None,
        typer.Option(
            "--cover-size",
            help=(
                "Cover size/ratio ('1600x2560', 'kindle', 'apple', 'WxH', or 'keep'; "
                "defaults to preset value or 1600x2560)."
            ),
        ),
    ] = None,
    cover_image: Annotated[
        Path | None,
        typer.Option(
            "--cover-image",
            help="Optional external image (JPG/PNG/WebP/TIFF/BMP) to set as the EPUB cover.",
        ),
    ] = None,
    fit_illustrations: Annotated[
        bool | None,
        typer.Option(
            "--fit-illustrations/--no-fit-illustrations",
            help=(
                "Crop portrait illustrations to the 3:4 e-reader screen ratio (1500x2000, "
                "separate from --cover-size); default preserves original aspect ratio uncropped."
            ),
        ),
    ] = None,
    rotate_landscape: Annotated[
        LandscapeRotateMode | None,
        typer.Option(
            "--rotate-landscape",
            case_sensitive=False,
            help=(
                "Optionally rotate horizontal/landscape interior illustrations 90 deg for "
                "full-screen Kindle/Kobo viewing: 'none', 'ccw' (top on left), or 'cw' "
                "(top on right). Defaults to preset value ('ccw' in 'pingu', 'none' otherwise)."
            ),
        ),
    ] = None,
    normalize_layout: Annotated[
        bool | None,
        typer.Option(
            "--normalize-layout/--no-normalize-layout",
            help=(
                "Fix Word/Calibre CSS-table dialogue indents, excessive left block margins, "
                "and double line-height."
            ),
        ),
    ] = None,
    toc_page: Annotated[
        TocPageMode | None,
        typer.Option(
            "--toc-page",
            case_sensitive=False,
            help=(
                "HTML TOC page handling during fix stage: 'none', 'standalone' "
                "(extract/generate contents.xhtml), or 'inline'. Defaults to preset value."
            ),
        ),
    ] = None,
    toc_title: Annotated[
        str | None,
        typer.Option(
            "--toc-title",
            help="Custom heading for the HTML TOC page (defaults to original heading or language).",
        ),
    ] = None,
    title_page: Annotated[
        bool | None,
        typer.Option(
            "--title-page/--no-title-page",
            help="Add a centered standalone titlepage.xhtml after the cover if none exists.",
        ),
    ] = None,
    title: Annotated[str | None, typer.Option("--title", help="Override book title.")] = None,
    author: Annotated[str | None, typer.Option("--author", help="Override book author.")] = None,
    language: Annotated[
        str | None, typer.Option("--lang", help="Override BCP 47 language.")
    ] = None,
    publisher: Annotated[
        str | None, typer.Option("--publisher", help="Override publisher metadata.")
    ] = None,
    date: Annotated[
        str | None, typer.Option("--date", help="Override publication date (YYYY-MM-DD).")
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Override synopsis/description.")
    ] = None,
    subjects: Annotated[
        list[str] | None,
        typer.Option("--subject", help="Replace subject/genre tag (repeatable)."),
    ] = None,
    series: Annotated[str | None, typer.Option("--series", help="Set series name.")] = None,
    series_index: Annotated[
        str | None, typer.Option("--series-index", help="Set volume/index in series.")
    ] = None,
    identifier: Annotated[
        str | None, typer.Option("--identifier", help="Override identifier/ISBN.")
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the forge report as JSON."),
    ] = False,
) -> None:
    """Run an all-in-one EPUB pipeline: clean repeated images, fix Kindle issues, and compress."""
    if not epub.is_file():
        console.print(f"[red]File not found:[/red] {epub}")
        raise typer.Exit(code=2)

    try:
        report = forge_epub(
            epub,
            output_path=output,
            preset=preset,
            in_place=in_place,
            clean_repeated=clean_repeated,
            clean_text_headers=clean_text_headers,
            min_repeats=min_repeats,
            max_area_ratio=max_area_ratio,
            clean_toc=clean_toc,
            fix_kindle=fix_kindle,
            compress=compress,
            quality=quality,
            min_quality=min_quality,
            max_width=max_width,
            max_height=max_height,
            max_mb=max_mb,
            keep_transparent_png=not flatten_alpha,
            cover_size=cover_size,
            cover_image=cover_image,
            fit_illustrations=fit_illustrations,
            rotate_landscape=rotate_landscape,
            normalize_layout=normalize_layout,
            toc_page=toc_page,
            toc_title=toc_title,
            title_page=title_page,
            title=title,
            author=author,
            language=language,
            publisher=publisher,
            date=date,
            description=description,
            subjects=subjects,
            identifier=identifier,
            series=series,
            series_index=series_index,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        _render_forge_report(report)

    if not report.audit_after.is_valid:
        raise typer.Exit(code=1)


@app.command("pdf2epub")
def pdf2epub_cmd(
    pdf: Annotated[Path, typer.Argument(help="Path to the input PDF file.")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination EPUB path (defaults to <name>.epub).",
        ),
    ] = None,
    title: Annotated[
        str | None,
        typer.Option("--title", help="Override book title metadata."),
    ] = None,
    author: Annotated[
        str | None,
        typer.Option("--author", help="Override book author metadata."),
    ] = None,
    language: Annotated[
        str,
        typer.Option("--lang", help="BCP 47 language code (e.g. en, es)."),
    ] = "en",
    publisher: Annotated[
        str | None, typer.Option("--publisher", help="Optional publisher metadata.")
    ] = None,
    date: Annotated[
        str | None,
        typer.Option("--date", help="Publication date YYYY-MM-DD (defaults to PDF date or today)."),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Optional synopsis/description.")
    ] = None,
    subjects: Annotated[
        list[str] | None,
        typer.Option("--subject", help="Optional subject/genre tag (repeatable)."),
    ] = None,
    series: Annotated[str | None, typer.Option("--series", help="Optional series name.")] = None,
    series_index: Annotated[
        str | None, typer.Option("--series-index", help="Optional volume/index in series.")
    ] = None,
    identifier: Annotated[
        str | None, typer.Option("--identifier", help="Optional identifier/ISBN.")
    ] = None,
    margin_top: Annotated[
        float,
        typer.Option("--margin-top", help="Top margin crop ratio [0.0, 0.45)."),
    ] = 0.07,
    margin_bottom: Annotated[
        float,
        typer.Option("--margin-bottom", help="Bottom margin crop ratio [0.0, 0.45)."),
    ] = 0.07,
    min_image_area: Annotated[
        float,
        typer.Option("--min-image-area", help="Minimum page-area ratio to keep an illustration."),
    ] = 0.05,
    repeat_threshold: Annotated[
        int,
        typer.Option(
            "--repeat-threshold",
            min=2,
            help="Discard images repeated across at least this many pages.",
        ),
    ] = 3,
    quality: Annotated[
        int,
        typer.Option("--quality", "-q", min=1, max=95, help="JPEG quality for illustrations."),
    ] = 85,
    extract_cover: Annotated[
        bool,
        typer.Option(
            "--cover/--no-cover",
            help="Automatically detect front-matter artwork (first N pages) as the EPUB cover.",
        ),
    ] = True,
    cover_search_pages: Annotated[
        int,
        typer.Option(
            "--cover-search-pages",
            min=1,
            help="Number of initial PDF pages to scan for a cover image (default 5).",
        ),
    ] = 5,
    cover_page: Annotated[
        int | None,
        typer.Option(
            "--cover-page",
            min=1,
            help="Explicit 1-based PDF page number to extract as cover (errors if no image).",
        ),
    ] = None,
    cover_image_index: Annotated[
        int | None,
        typer.Option(
            "--cover-image-index",
            min=1,
            help=(
                "Optional 1-based image index on --cover-page (or page 1) "
                "when multiple images exist."
            ),
        ),
    ] = None,
    cover_image: Annotated[
        Path | None,
        typer.Option(
            "--cover-image",
            help="External cover image (JPG/PNG/WebP/TIFF/BMP). Sidecar <pdf_stem>.<ext> is "
            "also detected automatically.",
        ),
    ] = None,
    cover_render_page: Annotated[
        int | None,
        typer.Option(
            "--cover-render-page",
            min=1,
            help=(
                "Explicit 1-based PDF page number to rasterize at high DPI as the EPUB cover "
                "(useful for composite, vector, or text-over-image covers)."
            ),
        ),
    ] = None,
    cover_size: Annotated[
        str,
        typer.Option(
            "--cover-size",
            help="Cover size/ratio ('1600x2560', 'kindle', 'apple', 'WxH', or 'keep').",
        ),
    ] = DEFAULT_COVER_SIZE,
    fit_illustrations: Annotated[
        bool,
        typer.Option(
            "--fit-illustrations/--no-fit-illustrations",
            help=(
                "Crop portrait illustrations to the 3:4 e-reader screen ratio (1500x2000, "
                "separate from --cover-size); default preserves original aspect ratio uncropped."
            ),
        ),
    ] = False,
    rotate_landscape: Annotated[
        LandscapeRotateMode,
        typer.Option(
            "--rotate-landscape",
            case_sensitive=False,
            help=(
                "Optionally rotate horizontal/landscape interior illustrations 90 deg for "
                "full-screen Kindle/Kobo viewing: 'none' (default), 'ccw' (top on left), "
                "or 'cw' (top on right). Never rotates the cover."
            ),
        ),
    ] = LandscapeRotateMode.NONE,
    toc_page: Annotated[
        TocPageMode,
        typer.Option(
            "--toc-page",
            case_sensitive=False,
            help=(
                "HTML TOC page mode: 'standalone' builds a dedicated contents.xhtml page "
                "(extracting printed TOC or generating from chapters, default), "
                "'inline' rebuilds printed TOC in place, 'none' disables HTML TOC pages."
            ),
        ),
    ] = TocPageMode.STANDALONE,
    toc_title: Annotated[
        str | None,
        typer.Option(
            "--toc-title",
            help=(
                "Custom heading for the HTML TOC page "
                "(defaults to original PDF heading or language standard, e.g. Contenido/Contents)."
            ),
        ),
    ] = None,
    title_page: Annotated[
        bool,
        typer.Option(
            "--title-page/--no-title-page",
            help="Create a centered standalone titlepage.xhtml after the cover (default enabled).",
        ),
    ] = True,
    tracking: Annotated[
        TrackingMode,
        typer.Option(
            "--tracking",
            case_sensitive=False,
            help=(
                "How to render wide letter-spaced (tracked) text once visual lines are merged: "
                "'css' normalizes words and preserves spacing via CSS letter-spacing (default), "
                "'plain' normalizes words without extra CSS, "
                "'keep' leaves literal spaces intact."
            ),
        ),
    ] = TrackingMode.CSS,
    tables: Annotated[
        TableMode,
        typer.Option(
            "--tables",
            case_sensitive=False,
            help=(
                "How to handle detected ruled multi-column PDF tables: 'image' rasterizes each "
                "table inline at high DPI so complex grids stay readable on Kindle/Kobo (default), "
                "or 'text' keeps raw extracted text."
            ),
        ),
    ] = TableMode.IMAGE,
    clean_headers_footers: Annotated[
        bool,
        typer.Option(
            "--clean-headers-footers/--no-clean-headers-footers",
            help=(
                "Automatically detect and strip repeated running headers, footers, and "
                "margin page numbers (default enabled)."
            ),
        ),
    ] = True,
    outline_depth: Annotated[
        int | None,
        typer.Option(
            "--outline-depth",
            min=0,
            help=(
                "Max depth of native PDF outline/bookmarks (doc.get_toc()) for chapter splitting: "
                "omit for auto (L1+L2 if <=80 entries, else L1), 0 to disable and use font "
                "heuristics only, or 1/2/3..."
            ),
        ),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the conversion report as JSON."),
    ] = False,
) -> None:
    """Convert a digitally typeset PDF into a clean reflowable EPUB (requires [pdf] extra)."""
    if not pdf.is_file():
        console.print(f"[red]File not found:[/red] {pdf}")
        raise typer.Exit(code=2)

    try:
        report = pdf_to_epub(
            pdf,
            output_path=output,
            title=title,
            author=author,
            language=language,
            publisher=publisher,
            date=date,
            description=description,
            subjects=subjects,
            identifier=identifier,
            series=series,
            series_index=series_index,
            margin_top_ratio=margin_top,
            margin_bottom_ratio=margin_bottom,
            min_illustration_area_ratio=min_image_area,
            repeated_image_threshold=repeat_threshold,
            jpeg_quality=quality,
            extract_cover=extract_cover,
            cover_size=cover_size,
            cover_search_pages=cover_search_pages,
            cover_page=cover_page,
            cover_image_index=cover_image_index,
            cover_image=cover_image,
            cover_render_page=cover_render_page,
            fit_illustrations=fit_illustrations,
            rotate_landscape=rotate_landscape,
            toc_page=toc_page,
            toc_title=toc_title,
            title_page=title_page,
            tracking=tracking,
            tables=tables,
            clean_headers_footers=clean_headers_footers,
            outline_depth=outline_depth,
        )
    except (FileNotFoundError, ImportError, ValueError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        _render_pdf_convert_report(report)

    if not report.audit_after.is_valid:
        raise typer.Exit(code=1)


@app.command("metadata")
def metadata_cmd(
    epub: Annotated[Path, typer.Argument(help="Path to the EPUB file.")],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination EPUB path when updating (defaults to <name>.meta.epub).",
        ),
    ] = None,
    in_place: Annotated[
        bool,
        typer.Option(
            "--in-place",
            help="Atomically overwrite the input EPUB when updating metadata.",
        ),
    ] = False,
    title: Annotated[str | None, typer.Option("--title", help="Set book title.")] = None,
    author: Annotated[str | None, typer.Option("--author", help="Set book author.")] = None,
    language: Annotated[str | None, typer.Option("--lang", help="Set BCP 47 language.")] = None,
    publisher: Annotated[str | None, typer.Option("--publisher", help="Set publisher.")] = None,
    date: Annotated[
        str | None, typer.Option("--date", help="Set publication date (YYYY-MM-DD).")
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Set book description/synopsis.")
    ] = None,
    subjects: Annotated[
        list[str] | None,
        typer.Option("--subject", help="Set subject/genre tag (repeatable; replaces existing)."),
    ] = None,
    clear_subjects: Annotated[
        bool,
        typer.Option("--clear-subjects", help="Remove all existing subject/genre tags."),
    ] = False,
    series: Annotated[str | None, typer.Option("--series", help="Set series name.")] = None,
    series_index: Annotated[
        str | None, typer.Option("--series-index", help="Set volume/index in series.")
    ] = None,
    identifier: Annotated[
        str | None, typer.Option("--identifier", help="Set identifier or ISBN.")
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit metadata or update report as JSON."),
    ] = False,
) -> None:
    """View or update EPUB Dublin Core and series metadata (non-destructive by default)."""
    if not epub.is_file():
        console.print(f"[red]File not found:[/red] {epub}")
        raise typer.Exit(code=2)

    has_updates = clear_subjects or any(
        val is not None
        for val in (
            title,
            author,
            language,
            publisher,
            date,
            description,
            subjects,
            series,
            series_index,
            identifier,
        )
    )

    if not has_updates:
        meta = read_epub_metadata(epub)
        if as_json:
            typer.echo(json.dumps(meta.to_dict(), indent=2, ensure_ascii=False))
        else:
            _render_metadata_table(meta, title=f"EPUB Metadata — {epub.name}")
        return

    try:
        report = update_epub_metadata(
            epub,
            output_path=output,
            in_place=in_place,
            title=title,
            author=author,
            language=language,
            publisher=publisher,
            date=date,
            description=description,
            subjects=subjects,
            clear_subjects=clear_subjects,
            identifier=identifier,
            series=series,
            series_index=series_index,
        )
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        _render_metadata_report(report)

    if report.audit_after is not None and not report.audit_after.is_valid:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
