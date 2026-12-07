"""Optional MCP 2.x stdio server exposing pingu-epubforge tools to AI agents.

Requires the optional ``[mcp]`` extra:
    pip install 'pingu-epubforge[mcp]'
    # or: uvx --from 'pingu-epubforge[mcp]' pingu-epubforge-mcp
"""

from __future__ import annotations

import importlib
from typing import Any

from pingu_epubforge.__version__ import __version__
from pingu_epubforge.core.cover_utils import DEFAULT_COVER_SIZE
from pingu_epubforge.core.models import (
    ForgePreset,
    LandscapeRotateMode,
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

_SERVER_INSTRUCTIONS = (
    "pingu-epubforge inspects, repairs, cleans, compresses, and builds standards-compliant "
    "EPUB files for Kindle, Kobo, and Apple Books.\n"
    "Operating guidelines:\n"
    "1. Always run inspect_epub first to diagnose issues and archive size.\n"
    "2. Keep operations non-destructive (in_place=False) unless the user explicitly asks to "
    "overwrite their original file.\n"
    "3. For clean_epub, preview with dry_run=True before deleting repeated images.\n"
    "4. Standardized front-matter options across convert_pdf_to_epub, fix_epub, and forge_epub:\n"
    "   - toc_page: 'standalone' (dedicated contents.xhtml page; default on convert_pdf_to_epub), "
    "'inline' (rebuild printed TOC paragraphs in place), or 'none' (default opt-in on fix/forge).\n"
    "   - toc_title: optional custom heading (defaults to printed PDF/EPUB heading or language "
    "standard such as 'Contenido' for es / 'Contents' for en). If toc_title_fallback_used is true "
    "in the result, let the user know they can customize it via toc_title.\n"
    "   - title_page: creates a centered standalone titlepage.xhtml after the cover (True by "
    "default on convert_pdf_to_epub; opt-in False on fix_epub/forge_epub).\n"
    "5. For convert_pdf_to_epub:\n"
    "   - tracking controls wide letter-spaced text once visual lines are merged: 'css' (default: "
    "clean words + CSS letter-spacing), 'plain' (clean words without CSS), or 'keep' (literal).\n"
    "   - clean_headers_footers (default True): strips repeated running headers, footers, and "
    "margin page numbers automatically.\n"
    "   - outline_depth (default None/auto): uses native PDF bookmarks/outline (doc.get_toc()) as "
    "primary chapter splitter (auto L1+L2 when <=80 entries else L1; 0 disables outline).\n"
    "   - cover_render_page (optional 1-based int): forces high-DPI page rasterization as cover "
    "(page 1 also auto-renders as fallback for composite/vector/text-over-image covers).\n"
    "   - tables ('image'|'text', default 'image'): rasterizes ruled multi-column PDF tables "
    "inline at high DPI so complex grids stay readable on e-readers.\n"
    "   - Check report.warnings for fixed-layout / scanned / high-vector-density PDF advisories.\n"
    "6. Illustration screen options across convert_pdf_to_epub, fix_epub, and forge_epub:\n"
    "   - fit_illustrations (default False): keeps native uncropped proportions; when True, fits\n"
    "     portrait illustrations to 3:4 screen ratio (1500x2000, separate from cover_size).\n"
    "   - rotate_landscape ('none'|'ccw'|'cw', default 'none'): rotates horizontal illustrations\n"
    "     90 deg for full-screen Kindle/Kobo viewing when turned sideways (never rotates cover).\n"
    "7. Forge standardization presets on forge_epub (explicit arguments always override):\n"
    "   - preset='none' (default): conservative (fix_kindle=True, other stages opt-in).\n"
    "   - preset='standard': full universal standardization (clean watermarks & repeated text "
    "headers/page numbers, fix Kindle, normalize CSS, standalone titlepage.xhtml + contents.xhtml, "
    "1600x2400 cover, compress <=45 MB / max_height=2048; no artwork rotation).\n"
    "   - preset='kindle': same full standardization with 1600x2560 Kindle cover (no rotation).\n"
    "   - preset='pingu' (author's opinionated signature preset): everything in 'kindle' PLUS "
    "rotate_landscape='ccw' (rotates horizontal interior spreads 90 deg CCW). Always inform the "
    "user clearly about these standardizing modifications when applying a preset.\n"
    "Read resource epubforge://guide/workflows for the full playbook."
)

_WORKFLOW_GUIDE_MARKDOWN = """\
# pingu-epubforge Workflow Guide (v0.3.0)

Use `pingu-epubforge` safely to inspect, repair, clean, compress, edit metadata, and convert
digitally typeset PDFs into standards-compliant EPUB 3 files.

## Safety Rules
1. **Non-destructive by default:** Never pass `in_place=True` unless explicitly requested.
2. **Audit first:** Call `inspect_epub` before modifying an existing EPUB.
3. **Preview before deleting repeated images/headers:** Call `clean_epub(..., dry_run=True)` first.
4. **Verify post-audit:** Always confirm `audit_after.is_valid == True` before reporting success.

## Standardized Front-Matter, Typography & PDF Intelligence (v0.3.0)
- **`toc_page` (`standalone` | `inline` | `none`)**:
  - `standalone` *(default in `convert_pdf_to_epub`, opt-in in `fix_epub`/`forge_epub`)*: builds a
    dedicated clickable `contents.xhtml` page, consolidating multi-page printed TOCs in place
    (never creating `contents_1.xhtml`) and falling back to generated clickable chapters whenever
    a printed TOC achieves 0 or `<25%` valid links.
  - `inline`: rebuilds broken printed-TOC paragraphs (`Prólogo ..... 3`) in place as `<ol>`.
  - `none` *(default in `fix_epub`/`forge_epub`)*: disables HTML TOC page generation/rebuilding.
- **`toc_title`**: optional custom heading (e.g. `"Índice"` or `"Table of Contents"`). When
  omitted, preserves the original printed heading or falls back to the language standard
  (`es` -> `"Contenido"`, `en` -> `"Contents"`). Mention this tip if `toc_title_fallback_used` is
  true.
- **`title_page` (bool)**: creates a centered standalone `titlepage.xhtml` right after the cover
  (`True` by default in `convert_pdf_to_epub`, `False` opt-in in `fix_epub`/`forge_epub`).
- **Repeated text headers/footers & page numbers**:
  - `clean_headers_footers` *(default `True` in `convert_pdf_to_epub`)*: automatically strips
    repeated running headers/footers and margin page numbers (`12`, `- 12 -`, `Página 12`) in PDFs.
  - `clean_text_headers` *(opt-in `False` in `clean_epub` / `preset="none"`, enabled in
    `standard`/`kindle`/`pingu` presets)*: removes repeated text headers/footers and leaked page
    numbers from EPUB XHTML while migrating anchor IDs and protecting scene dividers (`* * *`).
- **Native PDF outline (`outline_depth`, `convert_pdf_to_epub`)**:
  - Uses native PDF bookmarks (`doc.get_toc()`) for accurate chapter segmentation when available
    (default `None` = auto L1+L2 when `<= 80` entries else L1; pass `0` to force font heuristics,
    or `1`/`2`/`3` for an explicit max depth).
- **Composite / vector cover fallback (`cover_render_page`, `convert_pdf_to_epub`)**:
  - Automatically rasterizes page 1 at high DPI when it is a composite mosaic, vector cover, or
    full-bleed image with overlaid cover text, or force any 1-based page via `cover_render_page`.
- **Inline figures & complex PDF tables (`tables`, `convert_pdf_to_epub`)**:
  - Figures on mixed text+image pages are interleaved in vertical reading order
    (`<figure class="inline-figure">`) right between surrounding paragraphs, while full-page
    plates stay in centered SVG pages.
  - `tables` (`image` | `text`, default `image`): rasterizes ruled multi-column PDF tables at
    high DPI as inline figures and suppresses scrambled cell text so complex grids stay legible
    on Kindle/Kobo.
- **Fixed-layout / scanned / vector-heavy PDF warnings**:
  - Check `warnings` in `convert_pdf_to_epub` results: warns honestly when a PDF is heavily
    vector/fixed-layout or has >=30% pages without a selectable text layer.
- **`tracking` (`css` | `plain` | `keep`, `convert_pdf_to_epub`)**:
  - `css` *(default)*: merges fragmented visual lines, normalizes letter-spaced words for search
    and TTS, and preserves the visual spacing via CSS `p.tracked { letter-spacing: 0.22em }`.
  - `plain`: normalizes words into plain `<p>` without extra CSS.
  - `keep`: merges fragmented visual lines (never 1 letter per row) while keeping literal spaces.
- **Illustration layout (`fit_illustrations`, `rotate_landscape`)**:
  - `fit_illustrations` *(default `False`)*: preserves original uncropped illustration proportions
    by default (independent of the `1:1.6` bookshelf `cover_size`). Set `True` to fit portrait
    illustrations to the `3:4` e-reader screen ratio (`1500x2000`).
  - `rotate_landscape` (`none` | `ccw` | `cw`, default `none`): physically rotates horizontal
    illustrations 90 degrees (`ccw` = top on left, classic print standard; `cw` = top on right)
    for full-screen Kindle/Kobo viewing without ever rotating the book cover.

## Forge Presets (`forge_epub(..., preset=...)`)
Presets enable full EPUB standardization in one option while still letting any explicit parameter
override individual behaviors. Because presets actively standardize the book (removing repeated
watermarks and text headers/page numbers, normalizing CSS layout, adding `titlepage.xhtml` +
`contents.xhtml`, resizing the cover, compressing images, and in `pingu` rotating horizontal
spreads), clearly tell the user which modifications will be applied:

- **`none`** *(default)*: conservative — runs only `fix_kindle=True`; every other stage is opt-in.
- **`standard`** *(universal multi-reader: Apple Books / Kobo / tablets)*:
  `clean_repeated=True`, `clean_text_headers=True`, `fix_kindle=True`, `clean_toc=True`,
  `normalize_layout=True`, `toc_page="standalone"`, `title_page=True`, `cover_size="1600x2400"`
  (2:3), `compress=True`, `max_mb=45`, `max_height=2048`, `fit_illustrations=False`,
  `rotate_landscape="none"`.
- **`kindle`** *(Send to Kindle ready, no artwork rotation)*:
  identical to `standard`, except `cover_size="1600x2560"` (1:1.6 Kindle bookshelf standard).
- **`pingu`** *(author's opinionated signature preset)*:
  everything in `kindle` **plus** `rotate_landscape="ccw"` (rotates horizontal/landscape interior
  illustrations 90 degrees CCW for full-screen viewing when turning a Kindle/Kobo sideways; never
  rotates the cover).

## Recommended Flows
- **Kindle prep (existing EPUB):** `inspect_epub` -> `clean_epub(dry_run=True)` -> `forge_epub`
  with `preset="kindle"` (or `preset="pingu"` if the user wants horizontal spreads rotated 90 deg
  CCW for Kindle/Kobo, or `preset="standard"` for Apple Books/Kobo 2:3 covers).
- **PDF to EPUB:** `convert_pdf_to_epub` with `language` (`es`/`en`/etc.), optional `cover_image`,
  `cover_page`, or `cover_render_page`, `clean_headers_footers=True`, `outline_depth=None` (auto),
  `toc_page="standalone"`, `title_page=True`, `tracking="css"`.
"""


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
        cover_size: str = DEFAULT_COVER_SIZE,
        cover_image: str | None = None,
        fit_illustrations: bool = False,
        rotate_landscape: LandscapeRotateMode = LandscapeRotateMode.NONE,
        normalize_layout: bool = False,
        toc_page: TocPageMode = TocPageMode.NONE,
        toc_title: str | None = None,
        title_page: bool = False,
    ) -> dict[str, Any]:
        """Repair Kindle E999 structural and navigation defects non-destructively by default."""
        return fix_epub(
            input_path,
            output_path=output_path,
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
        cover_size: str = DEFAULT_COVER_SIZE,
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
            cover_size=cover_size,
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
        clean_text_headers: bool = False,
    ) -> dict[str, Any]:
        """Preview (dry_run=True) or remove repeated decorative images and text headers safely."""
        return clean_epub(
            input_path,
            output_path=output_path,
            in_place=in_place,
            dry_run=dry_run,
            min_repeats=min_repeats,
            max_area_ratio=max_area_ratio,
            hashes=hashes,
            clean_toc=clean_toc,
            clean_text_headers=clean_text_headers,
        ).to_dict()

    def forge_epub_tool(
        input_path: str,
        output_path: str | None = None,
        preset: ForgePreset = ForgePreset.NONE,
        in_place: bool = False,
        clean_repeated: bool | None = None,
        clean_text_headers: bool | None = None,
        min_repeats: int = 5,
        max_area_ratio: float | None = 0.5,
        clean_toc: bool | None = None,
        fix_kindle: bool | None = None,
        compress: bool | None = None,
        max_mb: float | None = None,
        quality: int = 82,
        min_quality: int = 65,
        max_width: int | None = None,
        max_height: int | None = None,
        flatten_alpha: bool = False,
        cover_size: str | None = None,
        cover_image: str | None = None,
        fit_illustrations: bool | None = None,
        rotate_landscape: LandscapeRotateMode | None = None,
        normalize_layout: bool | None = None,
        toc_page: TocPageMode | None = None,
        toc_title: str | None = None,
        title_page: bool | None = None,
        title: str | None = None,
        author: str | None = None,
        language: str | None = None,
        publisher: str | None = None,
        date: str | None = None,
        description: str | None = None,
        subjects: list[str] | None = None,
        identifier: str | None = None,
        series: str | None = None,
        series_index: str | None = None,
    ) -> dict[str, Any]:
        """Run clean -> fix -> compress in one safe, audited pipeline with optional presets."""
        return forge_epub(
            input_path,
            output_path=output_path,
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
        ).to_dict()

    def convert_pdf_to_epub_tool(
        input_path: str,
        output_path: str | None = None,
        title: str | None = None,
        author: str | None = None,
        language: str = "en",
        publisher: str | None = None,
        date: str | None = None,
        description: str | None = None,
        subjects: list[str] | None = None,
        identifier: str | None = None,
        series: str | None = None,
        series_index: str | None = None,
        margin_top_ratio: float = 0.07,
        margin_bottom_ratio: float = 0.07,
        min_illustration_area_ratio: float = 0.05,
        repeated_image_threshold: int = 3,
        jpeg_quality: int = 85,
        extract_cover: bool = True,
        cover_size: str = DEFAULT_COVER_SIZE,
        cover_search_pages: int = 5,
        cover_page: int | None = None,
        cover_image_index: int | None = None,
        cover_image: str | None = None,
        cover_render_page: int | None = None,
        fit_illustrations: bool = False,
        rotate_landscape: LandscapeRotateMode = LandscapeRotateMode.NONE,
        toc_page: TocPageMode = TocPageMode.STANDALONE,
        toc_title: str | None = None,
        title_page: bool = True,
        tracking: TrackingMode = TrackingMode.CSS,
        tables: TableMode = TableMode.IMAGE,
        clean_headers_footers: bool = True,
        outline_depth: int | None = None,
    ) -> dict[str, Any]:
        """Convert a digitally typeset PDF into a validated reflowable EPUB."""
        return pdf_to_epub(
            input_path,
            output_path=output_path,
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
            margin_top_ratio=margin_top_ratio,
            margin_bottom_ratio=margin_bottom_ratio,
            min_illustration_area_ratio=min_illustration_area_ratio,
            repeated_image_threshold=repeated_image_threshold,
            jpeg_quality=jpeg_quality,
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
        ).to_dict()

    def get_epub_metadata_tool(epub_path: str) -> dict[str, Any]:
        """Read Dublin Core and series metadata from an EPUB file."""
        return read_epub_metadata(epub_path).to_dict()

    def update_epub_metadata_tool(
        input_path: str,
        output_path: str | None = None,
        in_place: bool = False,
        title: str | None = None,
        author: str | None = None,
        language: str | None = None,
        publisher: str | None = None,
        date: str | None = None,
        description: str | None = None,
        subjects: list[str] | None = None,
        clear_subjects: bool = False,
        identifier: str | None = None,
        series: str | None = None,
        series_index: str | None = None,
    ) -> dict[str, Any]:
        """Update selected EPUB metadata fields non-destructively while keeping others intact."""
        return update_epub_metadata(
            input_path,
            output_path=output_path,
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
            "targets and footnote back-links, optionally strip TOC dot leaders, add a centered "
            "title page (title_page=True), rebuild/create an HTML TOC page "
            "(toc_page='standalone'|'inline'|'none', toc_title), and post-audit."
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
        title="Clean Repeated Images & Text Headers in EPUB",
        description=(
            "Detect and remove repeated margin/watermark/header images by SHA-256 hash and "
            "optionally repeated running text headers/footers and standalone page numbers "
            "(clean_text_headers=True) while preserving chapter anchor IDs (<p id='page_X'>) "
            "and scene dividers. Defaults to dry_run=True so candidates can be reviewed first."
        ),
        annotations=transform_ann,
    )(clean_epub_tool)
    server.tool(
        name="forge_epub",
        title="All-in-One EPUB Forge Pipeline",
        description=(
            "Run the combined EPUB optimization pipeline (clean repeated images/text headers -> "
            "metadata -> fix Kindle structural issues -> compress images) in an isolated temp "
            "workspace and write a validated output EPUB atomically. Supports preset='none' "
            "(default), 'standard' (full universal EPUB standardization, 1600x2400 cover), "
            "'kindle' (full standardization with 1600x2560 cover, <=45 MB, no rotation), and "
            "'pingu' (author's opinionated preset: everything in 'kindle' PLUS 90 deg CCW "
            "rotation of horizontal interior spreads). Explicit arguments always override presets."
        ),
        annotations=transform_ann,
    )(forge_epub_tool)
    server.tool(
        name="convert_pdf_to_epub",
        title="Convert Typeset PDF to Reflowable EPUB",
        description=(
            "Convert a digitally typeset PDF into a clean reflowable EPUB using bounding-box "
            "geometry and native PDF outlines (outline_depth, auto by default): margin cropping, "
            "running header/footer/page-number cleanup (clean_headers_footers=True), composite/"
            "vector page-1 cover rasterization fallback (and explicit cover_render_page), "
            "repeated/tiny image filtering, centered full-page SVG illustrations, visual-line "
            "fragment merging with tracking='css'|'plain'|'keep', standalone titlepage.xhtml "
            "and consolidated clickable contents.xhtml, fixed-layout/vector warnings, and EPUB 3 "
            "navigation. Requires [pdf] extra."
        ),
        annotations=transform_ann,
    )(convert_pdf_to_epub_tool)
    server.tool(
        name="get_epub_metadata",
        title="Read EPUB Metadata",
        description=(
            "Read Dublin Core and series metadata (title, author, language, publisher, date, "
            "description, subjects, identifier, series, series_index) from an EPUB file."
        ),
        annotations=readonly_ann,
    )(get_epub_metadata_tool)
    server.tool(
        name="update_epub_metadata",
        title="Update EPUB Metadata",
        description=(
            "Update selected Dublin Core and series metadata fields in an EPUB non-destructively "
            "(leaving unspecified fields untouched), syncing toc.ncx docTitle and post-auditing."
        ),
        annotations=transform_ann,
    )(update_epub_metadata_tool)

    # MCP 2.x Resource exposing the full agent workflow guide directly from the server
    def workflow_guide_resource() -> str:
        """Return the complete pingu-epubforge workflow playbook for AI assistants."""
        return _WORKFLOW_GUIDE_MARKDOWN

    server.resource(
        "epubforge://guide/workflows",
        name="workflow_guide",
        title="pingu-epubforge Workflow Guide",
        description=(
            "Complete safety rules, front-matter options (toc_page, toc_title, title_page), "
            "tracking modes (css/plain/keep), and recommended workflows for pingu-epubforge."
        ),
        mime_type="text/markdown",
    )(workflow_guide_resource)

    # MCP 2.x Guided Prompts for one-click workflows in compatible AI apps
    def prepare_epub_for_kindle_prompt(epub_path: str, max_mb: float = 45.0) -> str:
        """Guide the assistant to audit, preview repeated images, and forge an EPUB for Kindle."""
        return (
            f"Prepare '{epub_path}' for Send to Kindle (target <= {max_mb} MB) non-destructively:\n"
            "1. Call inspect_epub first and summarize errors, warnings, and image sizes.\n"
            "2. If duplicate/repeated images exist, call clean_epub with dry_run=True and show "
            "the candidates before removing them.\n"
            "3. Call forge_epub with preset='kindle' (or preset='pingu' if the user wants "
            "horizontal spreads rotated 90 deg CCW for full-screen Kindle viewing; or "
            "preset='standard' for Apple Books/Kobo 2:3 covers) and max_mb="
            f"{max_mb}. Clearly inform the user of the standardizing modifications applied "
            "(watermark cleanup, CSS normalization, standalone title/TOC pages, compression, "
            "and rotation if 'pingu').\n"
            "4. Verify audit_after.is_valid is True and report size savings and output path."
        )

    def convert_pdf_to_epub_guided_prompt(pdf_path: str, language: str = "es") -> str:
        """Guide the assistant to convert a PDF to EPUB with clean title page, TOC, and tracking."""
        return (
            f"Convert '{pdf_path}' into a reflowable EPUB (language='{language}'):\n"
            "1. Call convert_pdf_to_epub with title_page=True, toc_page='standalone', "
            "tracking='css', and language="
            f"'{language}'.\n"
            "2. Check audit_after.is_valid, has_cover, has_title_page, toc_page_source, "
            "toc_page_title, and inline_toc_entries_linked.\n"
            "3. If toc_title_fallback_used is True, mention the default heading used and remind "
            "the user they can customize it with toc_title (or switch tracking to 'plain'/'keep', "
            "or enable rotate_landscape='ccw'/'cw' for full-screen Kindle landscape illustrations)."
        )

    def audit_and_fix_epub_prompt(epub_path: str) -> str:
        """Guide the assistant to inspect an EPUB and apply safe structural repairs."""
        return (
            f"Inspect and repair '{epub_path}' non-destructively:\n"
            "1. Call inspect_epub to list every structural or Kindle E999 issue.\n"
            "2. Call fix_epub with clean_toc=True (and optional toc_page='standalone', "
            "title_page=True, normalize_layout=True if broken TOC/title/layout issues exist).\n"
            "3. Confirm audit_after.is_valid is True and summarize all actions applied."
        )

    server.prompt(
        name="prepare_epub_for_kindle",
        title="Prepare EPUB for Send to Kindle",
        description="Guided audit -> preview repeated images -> forge pipeline for Kindle.",
    )(prepare_epub_for_kindle_prompt)
    server.prompt(
        name="convert_pdf_to_epub_guided",
        title="Convert PDF to Reflowable EPUB",
        description="Guided PDF-to-EPUB conversion with title page, clickable TOC, and tracking.",
    )(convert_pdf_to_epub_guided_prompt)
    server.prompt(
        name="audit_and_fix_epub",
        title="Audit & Repair EPUB",
        description="Guided structural audit and non-destructive repair workflow.",
    )(audit_and_fix_epub_prompt)

    return server


def main() -> None:
    """Entry point for the ``pingu-epubforge-mcp`` stdio MCP 2.x server."""
    server = create_mcp_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
