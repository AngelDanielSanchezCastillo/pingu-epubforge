"""Optional MCP 2.x stdio server exposing pingu-epubforge tools to AI agents.

Requires the optional ``[mcp]`` extra:
    pip install 'pingu-epubforge[mcp]'
    # or: uvx --from 'pingu-epubforge[mcp]' pingu-epubforge-mcp
"""

from __future__ import annotations

import importlib
from typing import Any

from pingu_epubforge.__version__ import __version__
from pingu_epubforge.tools.auditor import audit_epub
from pingu_epubforge.tools.cleaner import clean_epub
from pingu_epubforge.tools.compressor import compress_epub
from pingu_epubforge.tools.forge import forge_epub
from pingu_epubforge.tools.kindle_fixer import fix_epub
from pingu_epubforge.tools.pdf_converter import pdf_to_epub

_SERVER_INSTRUCTIONS = (
    "pingu-epubforge inspects, repairs, cleans, compresses, and builds standards-compliant "
    "EPUB files. Prefer running inspect_epub first to diagnose issues. Keep operations "
    "non-destructive (in_place=False) unless the user explicitly asks to overwrite their file. "
    "For clean_epub_file, preview with dry_run=True before deleting repeated images."
)


def _import_mcp_sdk() -> tuple[Any, Any]:
    """Lazily import MCP 2.x ``MCPServer`` and ``ToolAnnotations``."""
    try:
        server_mod = importlib.import_module("mcp.server")
        types_mod = importlib.import_module("mcp.types")
    except ModuleNotFoundError as exc:
        raise ImportError(
            "MCP SDK 2.x is required for pingu-epubforge-mcp. Install the optional [mcp] extra:\n"
            "  pip install 'pingu-epubforge[mcp]'  (or: uv add 'pingu-epubforge[mcp]')"
        ) from exc

    mcp_server_cls = getattr(server_mod, "MCPServer", None)
    tool_annotations_cls = getattr(types_mod, "ToolAnnotations", None)
    if mcp_server_cls is None or tool_annotations_cls is None:
        raise ImportError(
            "pingu-epubforge-mcp requires MCP SDK >= 2.0.0 (providing mcp.server.MCPServer). "
            "Upgrade with: pip install 'mcp>=2.0.0'"
        )
    return mcp_server_cls, tool_annotations_cls


def create_mcp_server() -> Any:
    """Create and configure the ``pingu-epubforge`` MCP 2.x server instance."""
    mcp_server_cls, tool_annotations_cls = _import_mcp_sdk()

    server = mcp_server_cls(
        name="pingu-epubforge",
        title="pingu-epubforge",
        description=(
            "Inspect, repair, compress, clean, and build standards-compliant EPUB files "
            "for Kindle, Kobo, and Apple Books."
        ),
        instructions=_SERVER_INSTRUCTIONS,
        version=__version__,
    )

    readonly_ann = tool_annotations_cls(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    transform_ann = tool_annotations_cls(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )

    def inspect_epub_tool(epub_path: str) -> dict[str, Any]:
        """Run a full structural and Kindle-compatibility audit on an EPUB file."""
        return audit_epub(epub_path).to_dict()

    def fix_epub_tool(
        input_path: str,
        output_path: str | None = None,
        in_place: bool = False,
        clean_toc: bool = False,
    ) -> dict[str, Any]:
        """Repair Kindle E999 structural and navigation defects non-destructively by default."""
        return fix_epub(
            input_path,
            output_path=output_path,
            in_place=in_place,
            clean_toc=clean_toc,
        ).to_dict()

    def compress_epub_tool(
        input_path: str,
        output_path: str | None = None,
        in_place: bool = False,
        quality: int = 82,
        max_width: int | None = None,
        max_height: int | None = None,
        max_mb: float | None = None,
        min_quality: int = 65,
        flatten_alpha: bool = False,
    ) -> dict[str, Any]:
        """Optimize PNG/JPEG assets inside an EPUB and optionally target a maximum size."""
        return compress_epub(
            input_path,
            output_path=output_path,
            in_place=in_place,
            quality=quality,
            max_width=max_width,
            max_height=max_height,
            max_mb=max_mb,
            min_quality=min_quality,
            keep_transparent_png=not flatten_alpha,
        ).to_dict()

    def clean_epub_tool(
        input_path: str,
        output_path: str | None = None,
        in_place: bool = False,
        dry_run: bool = True,
        min_repeats: int = 5,
        max_area_ratio: float | None = 0.5,
        hashes: list[str] | None = None,
        clean_toc: bool = False,
    ) -> dict[str, Any]:
        """Preview (dry_run=True) or remove repeated decorative images with anchor preservation."""
        return clean_epub(
            input_path,
            output_path=output_path,
            in_place=in_place,
            dry_run=dry_run,
            min_repeats=min_repeats,
            max_area_ratio=max_area_ratio,
            hashes=hashes,
            clean_toc=clean_toc,
        ).to_dict()

    def forge_epub_tool(
        input_path: str,
        output_path: str | None = None,
        in_place: bool = False,
        clean_repeated: bool = False,
        min_repeats: int = 5,
        max_area_ratio: float | None = 0.5,
        clean_toc: bool = False,
        fix_kindle: bool = True,
        compress: bool = False,
        max_mb: float | None = None,
        quality: int = 82,
        min_quality: int = 65,
        max_width: int | None = None,
        max_height: int | None = None,
        flatten_alpha: bool = False,
    ) -> dict[str, Any]:
        """Run clean -> fix -> compress in one safe, audited pipeline."""
        return forge_epub(
            input_path,
            output_path=output_path,
            in_place=in_place,
            clean_repeated=clean_repeated,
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
        ).to_dict()

    def convert_pdf_to_epub_tool(
        input_path: str,
        output_path: str | None = None,
        title: str | None = None,
        author: str | None = None,
        language: str = "en",
        margin_top_ratio: float = 0.07,
        margin_bottom_ratio: float = 0.07,
        min_illustration_area_ratio: float = 0.15,
        repeated_image_threshold: int = 3,
        jpeg_quality: int = 85,
    ) -> dict[str, Any]:
        """Convert a digitally typeset PDF into a validated reflowable EPUB."""
        return pdf_to_epub(
            input_path,
            output_path=output_path,
            title=title,
            author=author,
            language=language,
            margin_top_ratio=margin_top_ratio,
            margin_bottom_ratio=margin_bottom_ratio,
            min_illustration_area_ratio=min_illustration_area_ratio,
            repeated_image_threshold=repeated_image_threshold,
            jpeg_quality=jpeg_quality,
        ).to_dict()

    server.tool(
        name="inspect_epub",
        title="Inspect / Audit EPUB",
        description=(
            "Audit an EPUB file for ZIP/mimetype compliance, Kindle E999 Unicode NFD/NFC "
            "mismatches, broken manifest/spine/NCX/NAV/footnote links, missing UTF-8 "
            "declarations, OS junk, and duplicate images."
        ),
        annotations=readonly_ann,
    )(inspect_epub_tool)
    server.tool(
        name="fix_epub",
        title="Repair EPUB for Kindle & E-Readers",
        description=(
            "Apply safe deterministic repairs: strip OS junk, normalize non-ASCII/NFD filenames "
            "to ASCII and update references, add UTF-8 XML declarations, repair broken NCX/NAV "
            "targets and footnote back-links, optionally strip TOC dot leaders, and post-audit."
        ),
        annotations=transform_ann,
    )(fix_epub_tool)
    server.tool(
        name="compress_epub",
        title="Compress EPUB Images",
        description=(
            "Optimize images inside an EPUB: convert opaque PNGs to collision-safe JPEGs while "
            "preserving truly transparent PNGs by default, optionally downscale with max_width/"
            "max_height, or hit a target size in megabytes with max_mb."
        ),
        annotations=transform_ann,
    )(compress_epub_tool)
    server.tool(
        name="clean_epub",
        title="Clean Repeated Images in EPUB",
        description=(
            "Detect and remove repeated margin/watermark/header images by SHA-256 hash while "
            "preserving chapter anchor IDs (<p id='page_X'>) referenced by toc.ncx. Defaults to "
            "dry_run=True so candidates can be reviewed before modifying the EPUB."
        ),
        annotations=transform_ann,
    )(clean_epub_tool)
    server.tool(
        name="forge_epub",
        title="All-in-One EPUB Forge Pipeline",
        description=(
            "Run the combined EPUB optimization pipeline (clean repeated images -> fix Kindle "
            "structural issues -> compress images to target size) in an isolated temp workspace "
            "and write a validated output EPUB atomically."
        ),
        annotations=transform_ann,
    )(forge_epub_tool)
    server.tool(
        name="convert_pdf_to_epub",
        title="Convert Typeset PDF to Reflowable EPUB",
        description=(
            "Convert a digitally typeset PDF into a clean reflowable EPUB using bounding-box "
            "geometry (margin cropping, repeated/tiny image filtering, full-page illustration "
            "pages, paragraph reconstruction, and chapter/TOC detection). Requires [pdf] extra."
        ),
        annotations=transform_ann,
    )(convert_pdf_to_epub_tool)

    return server


def main() -> None:
    """Entry point for the ``pingu-epubforge-mcp`` stdio MCP 2.x server."""
    server = create_mcp_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
