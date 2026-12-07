---
name: pingu-epubforge
description: >-
  Use this skill when the user wants to inspect, validate, repair (Kindle E999,
  broken TOC/footnotes, Unicode filenames), add standardized title/TOC pages,
  compress (PNG to JPEG, target size under 45 MB), clean repeated margin/watermark
  images, or convert a digitally typeset PDF into a reflowable EPUB using the
  pingu-epubforge CLI or MCP server.
---

# pingu-epubforge Agent Skill

Use `pingu-epubforge` to inspect, clean, repair, compress, and build standards-compliant EPUB files safely without losing text or breaking table-of-contents anchors.

## Invocation (CLI or MCP 2.x)

- **If the `pingu-epubforge` MCP server is connected**, prefer calling its MCP tools directly (`inspect_epub`, `fix_epub`, `compress_epub`, `clean_epub`, `forge_epub`, `convert_pdf_to_epub`, `get_epub_metadata`, `update_epub_metadata`) and read `epubforge://guide/workflows` if you need a quick reference.
- **Via CLI**, prefer whichever command is available in the user's environment, and **always pass `--json`** so output is deterministic and easy to parse:
  - Installed in current environment: `pingu-epubforge <command> ... --json` (or `epubforge`)
  - Zero-install via `uv`: `uvx pingu-epubforge <command> ... --json`
  - With PDF support (`pdf2epub`): `uvx --from "pingu-epubforge[pdf]" pingu-epubforge pdf2epub ... --json`

## Safety Rules

1. **Non-destructive by default:** Never pass `--in-place` unless the user explicitly asks to overwrite their original `.epub`. Default outputs (`*.fixed.epub`, `*.compressed.epub`, `*.cleaned.epub`, `*.forged.epub`) or `-o <path>` preserve the original file.
2. **Audit first:** Before modifying any EPUB, run `inspect` to identify the exact issues and archive size.
3. **Preview before deleting images:** Before running `clean` on repeated images, run `clean --dry-run --json` and summarize the candidate groups (hash, copies, dimensions, bytes saved) for the user, unless the user explicitly asked for an automatic one-step `forge --clean-repeated`.
4. **Always verify post-audit:** After every mutating command, confirm `audit_after.is_valid == true` in the JSON output before reporting success.

## Recommended Workflows

### 1. Diagnose an EPUB (`inspect`)

```bash
pingu-epubforge inspect book.epub --json
```

Key JSON fields to summarize for the user:
- `is_valid`, `error_count`, `warning_count`
- `issues[]` (`code`, `severity`, `location`, `message`) — e.g. `UNICODE_NFD_MISMATCH`, `NCX_MISSING_FILE`, `BROKEN_FOOTNOTE_BACKLINK`, `MISSING_XML_UTF8_DECL`, `OS_JUNK_FILE`
- `media` (`total_archive_bytes`, `png_count`, `jpeg_count`, `duplicate_groups[]`)

Note: `inspect` exits with code `1` when `is_valid` is `false` (this is expected; still parse stdout JSON).

### 2. Repair Kindle / E-Reader Compatibility (`fix`)

```bash
pingu-epubforge fix book.epub --clean-toc --json
```

Use when `inspect` reports Unicode NFD/non-ASCII filenames, broken `toc.ncx` / `nav.xhtml` targets, misaligned footnote back-links, missing UTF-8 XML declarations, EPUB 2/3 OPF schema mismatches (`EPUB2_INVALID_PROPERTIES`, `EPUB3_MISSING_MODIFIED`, `EPUB3_MISSING_SVG_PROPERTY`), OS junk, or dot-leader page numbers in the TOC.

Optional front-matter & layout upgrades (opt-in on `fix` and `forge`):
- `--normalize-layout`: fixes Word/Calibre CSS-table dialogue indents and double line spacing.
- `--toc-page standalone|inline|none` *(default `none`)*: `standalone` extracts broken printed TOC paragraphs or generates a clickable `contents.xhtml` page; `inline` rebuilds printed TOC paragraphs in place. Customize its heading with `--toc-title "Índice"`.
- `--title-page` *(default `--no-title-page`)*: adds a centered standalone `titlepage.xhtml` after the cover if none exists.
- `--fit-illustrations` *(default `--no-fit-illustrations`)*: crops portrait illustrations to the `3:4` e-reader screen ratio (`1500x2000`, separate from `--cover-size`).
- `--rotate-landscape none|ccw|cw` *(default `none`)*: physically rotates horizontal/landscape interior illustrations 90° (`ccw` = top on left, `cw` = top on right) so they fill Kindle/Kobo screens when turned sideways (never rotates the cover).

### 3. Reduce File Size (`compress`)

```bash
pingu-epubforge compress book.epub --max-mb 45 --max-height 2048 --json
```

- Converts opaque PNGs (including opaque RGBA) to collision-safe JPEGs while preserving genuinely transparent PNGs by default.
- Add `--flatten-alpha` only if the user agrees to flatten transparent PNGs onto white for extra size savings.
- Check `target_met`, `saved_percent`, `quality_used`, and `audit_after.is_valid`.

### 4. Remove Repeated Margin / Watermark Images & Running Text Headers (`clean`)

Step 1 — Preview first:

```bash
pingu-epubforge clean book.epub --dry-run --min-repeats 5 --clean-text-headers --json
```

Step 2 — Apply (optionally targeting specific hashes from `candidates[].sha256` with `--hash <prefix>`):

```bash
pingu-epubforge clean book.epub --min-repeats 5 --clean-text-headers --clean-toc --json
```

- Preserves chapter/page anchor `id` attributes (e.g. `<p id="page_12">`) by migrating them to the next sibling element or keeping a lightweight anchor so `toc.ncx` links remain valid.
- `--clean-text-headers` (opt-in on `clean`, enabled in `standard`/`kindle`/`pingu` forge presets) removes repeated running headers/footers and standalone page numbers while protecting scene dividers (`* * *`) and chapter headings.
- The `--max-area-ratio 0.5` safeguard protects full-page illustrations from accidental removal.

### 5. All-in-One Preparation (`forge`)

When the user wants a book fully prepared for Send to Kindle, Kobo, or Apple Books in one step, use `--preset` (any individual flag always overrides the preset):

```bash
# Kindle-ready full standardization (no artwork rotation)
pingu-epubforge forge book.epub --preset kindle --json

# Author's opinionated "pingu" preset (Kindle standardization + 90° CCW rotation of horizontal spreads)
pingu-epubforge forge book.epub --preset pingu --lang es --json

# Universal multi-reader preset (Apple Books / Kobo 2:3 cover, no rotation)
pingu-epubforge forge book.epub --preset standard --json

# Manual / explicit flags (default --preset none)
pingu-epubforge forge book.epub --max-mb 45 --clean-repeated --fix-kindle --clean-toc --json
```

**What each `--preset` modifies (always inform the user clearly before/after applying):**
- `none` *(default)*: conservative — only `--fix-kindle` is enabled; every other transformation is opt-in.
- `standard`: full universal standardization — removes repeated watermarks (`--clean-repeated`) and repeated text headers/page numbers (`--clean-text-headers`), repairs Kindle/EPUB structure (`--fix-kindle`), strips TOC dot leaders (`--clean-toc`), normalizes Word/Calibre CSS (`--normalize-layout`), adds centered `titlepage.xhtml` (`--title-page`) and clickable `contents.xhtml` (`--toc-page standalone`), normalizes cover to `1600x2400` (2:3), and compresses images (`--compress --max-height 2048 --max-mb 45`). Leaves interior illustrations uncropped and unrotated.
- `kindle`: identical full standardization to `standard`, targeting Kindle's `1600x2560` (1:1.6) bookshelf cover ratio (no artwork rotation).
- `pingu` *(author's opinionated signature preset)*: everything in `kindle` **plus** `--rotate-landscape ccw` (physically rotates horizontal/landscape interior spreads 90° CCW for full-screen e-reader viewing; never rotates the cover). Override any piece anytime (e.g. `--preset pingu --rotate-landscape none` or `--preset pingu --no-title-page`).

Runs `clean` → `metadata` → `fix` → `compress` in an isolated temporary workspace, writes `<name>.forged.epub` atomically, and audits the final archive.

### 6. Inspect or Edit Metadata (`metadata`)

```bash
# Read current metadata without modifying the EPUB
pingu-epubforge metadata book.epub --json

# Update selected fields (unspecified fields remain untouched)
pingu-epubforge metadata book.epub --title "Book Title" --author "Author Name" --series "My Series" --series-index 1 --lang en --json
```

### 7. Convert a Typeset PDF to Reflowable EPUB (`pdf2epub`)

Requires the optional `[pdf]` extra (`pymupdf`):

```bash
pingu-epubforge pdf2epub manuscript.pdf -o book.epub --title "Book Title" --author "Author Name" --lang en --json
```

- **Front-matter pages (enabled by default, configurable):**
  - `--title-page / --no-title-page` *(default `--title-page`)*: creates a centered standalone `titlepage.xhtml` after the cover (preserving PDF title styling when detected, or standard formatting).
  - `--toc-page standalone|inline|none` *(default `standalone`)*: builds a dedicated clickable `contents.xhtml` page (extracting a printed text TOC if present, or generating one from detected chapters while keeping any image-based TOC artwork intact). Use `inline` to keep a printed TOC inside its original chapter, or `none` to disable HTML TOC pages.
  - `--toc-title <text>`: overrides the HTML TOC heading; otherwise preserves the PDF's printed heading or falls back by `--lang` (`es` → `"Contenido"`, `en` → `"Contents"`). When `toc_title_fallback_used` is `true` in JSON, remind the user they can customize it with `--toc-title`.
- **Visual-line merging & tracked text (`--tracking`):**
  - Fragments sharing the same visual line are always merged left-to-right (preventing 1-letter-per-row splits and broken URLs).
  - `--tracking css|plain|keep` *(default `css`)*: `css` normalizes wide letter-spaced text for search/TTS and preserves the visual spacing with CSS `p.tracked { letter-spacing: 0.22em }`; `plain` normalizes to plain `<p>`; `keep` preserves literal spaces.
- **Running headers/footers, PDF outline, tables & fixed-layout warnings:**
  - `--clean-headers-footers / --no-clean-headers-footers` *(default enabled)*: strips repeated running headers, footers, rotated margin barcodes, and margin page numbers (`12`, `- 12 -`, `Página 12`) automatically beyond `--margin-top` / `--margin-bottom`.
  - `--outline-depth <int>`: uses native PDF bookmarks (`doc.get_toc()`) for chapter splitting (omit for auto: L1+L2 when `<= 80` entries else L1; `0` disables outline and uses font heuristics only; `1`/`2`/`3` sets explicit depth).
  - `--tables image|text` *(default `image`)*: rasterizes ruled multi-column PDF tables inline at high DPI so complex grids stay legible on Kindle/Kobo instead of breaking into scrambled text.
  - Inline figures on mixed text+image pages are interleaved in vertical reading order (`<figure class="inline-figure">`) directly between surrounding paragraphs.
  - Always check `warnings[]` in JSON output: reports honest advisories when a PDF is fixed-layout, heavily vector-illustrated, or has `>= 30%` pages without a selectable text layer.
- Adjust `--margin-top` / `--margin-bottom` (defaults `0.07`) if extra margin cropping is needed.
- Adjust `--min-image-area` (default `0.05`) or `--repeat-threshold` (default `3`) if illustrations are over- or under-filtered.
- Cover resolution priority: `--cover-image <file>` (JPG/PNG/WebP/TIFF/BMP → JPEG) → `--cover-render-page N` (high-DPI page rasterization) → `--cover-page N` (optional `--cover-image-index K` when a page holds multiple visible images; errors if none) → automatic sidecar image with the same filename next to the PDF (e.g. `book.pdf` + `book.tiff`) → auto-detect embedded cover within the first 5 pages (`--cover-search-pages`) → automatic page-1 rasterization fallback for composite, vector, or text-over-image covers. Normalized to `1600x2560` (`1:1.6`) by default; override with `--cover-size WxH` / `apple` / `keep` or `--no-cover`. Dedicated illustration pages are centered in full-page SVG wrappers preserving original uncropped aspect ratios by default; pass `--fit-illustrations` to fit portrait art to the `3:4` e-reader screen ratio (`1500x2000`, independent of `--cover-size`), and optionally `--rotate-landscape ccw|cw` to rotate horizontal/landscape spreads 90° for full-screen Kindle/Kobo viewing (combinable with `--fit-illustrations`; never rotates the cover).

## Reporting Results to the User

Always present a concise summary containing:
- Output file path
- Before/after file size and percentage saved (when applicable)
- Key repairs/removals performed (actions, migrated anchors, converted images)
- Post-audit status (`audit_after.is_valid`, remaining errors/warnings)
