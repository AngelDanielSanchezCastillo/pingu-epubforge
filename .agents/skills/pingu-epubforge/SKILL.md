---
name: pingu-epubforge
description: >-
  Use this skill when the user wants to inspect, validate, repair (Kindle E999,
  broken TOC/footnotes, Unicode filenames), compress (PNG to JPEG, target size
  under 45 MB), clean repeated margin/watermark images, or convert a digitally
  typeset PDF into a reflowable EPUB using the pingu-epubforge CLI.
---

# pingu-epubforge Agent Skill

Use `pingu-epubforge` to inspect, clean, repair, compress, and build standards-compliant EPUB files safely without losing text or breaking table-of-contents anchors.

## Invocation

Prefer whichever command is available in the user's environment, and **always pass `--json`** so output is deterministic and easy to parse:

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

Use when `inspect` reports Unicode NFD/non-ASCII filenames, broken `toc.ncx` / `nav.xhtml` targets, misaligned footnote back-links, missing UTF-8 XML declarations, EPUB 2/3 OPF schema mismatches (`EPUB2_INVALID_PROPERTIES`, `EPUB3_MISSING_MODIFIED`, `EPUB3_MISSING_SVG_PROPERTY`), OS junk, or dot-leader page numbers in the TOC. Add `--normalize-layout` when Word/Calibre exports cause huge whole-paragraph dialogue indents (`display: table` + left padding) or double line spacing.

### 3. Reduce File Size (`compress`)

```bash
pingu-epubforge compress book.epub --max-mb 45 --max-height 2048 --json
```

- Converts opaque PNGs (including opaque RGBA) to collision-safe JPEGs while preserving genuinely transparent PNGs by default.
- Add `--flatten-alpha` only if the user agrees to flatten transparent PNGs onto white for extra size savings.
- Check `target_met`, `saved_percent`, `quality_used`, and `audit_after.is_valid`.

### 4. Remove Repeated Margin / Watermark Images (`clean`)

Step 1 — Preview first:

```bash
pingu-epubforge clean book.epub --dry-run --min-repeats 5 --json
```

Step 2 — Apply (optionally targeting specific hashes from `candidates[].sha256` with `--hash <prefix>`):

```bash
pingu-epubforge clean book.epub --min-repeats 5 --clean-toc --json
```

- Preserves chapter/page anchor `id` attributes (e.g. `<p id="page_12">`) by migrating them to the next sibling element or keeping a lightweight anchor so `toc.ncx` links remain valid.
- The `--max-area-ratio 0.5` safeguard protects full-page illustrations from accidental removal.

### 5. All-in-One Preparation (`forge`)

When the user wants a book fully prepared for Send to Kindle or Kobo in one step:

```bash
pingu-epubforge forge book.epub --max-mb 45 --clean-repeated --fix-kindle --clean-toc --json
```

Runs `clean` → `fix` → `compress` in an isolated temporary workspace, writes `<name>.forged.epub` atomically, and audits the final archive.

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

- Adjust `--margin-top` / `--margin-bottom` (defaults `0.07`) if running headers or page numbers remain.
- Adjust `--min-image-area` (default `0.15`) or `--repeat-threshold` (default `3`) if illustrations are over- or under-filtered.
- Cover resolution priority: `--cover-image <file>` (JPG/PNG/WebP/TIFF/BMP → JPEG) → `--cover-page N` (optional `--cover-image-index K` when a page holds multiple visible images; errors if none) → automatic sidecar image with the same filename next to the PDF (e.g. `book.pdf` + `book.tiff`) → auto-detect within the first 5 pages (`--cover-search-pages`, automatically ignoring off-page pasteboard images and preferring portrait artwork). Normalized to `1600x2560` (`1:1.6`) by default; override with `--cover-size WxH` / `apple` / `keep` or `--no-cover`. Dedicated illustration pages are centered in full-page SVG wrappers (`--fit-illustrations`, opt out with `--no-fit-illustrations`) while horizontal artwork is never cropped.

## Reporting Results to the User

Always present a concise summary containing:
- Output file path
- Before/after file size and percentage saved (when applicable)
- Key repairs/removals performed (actions, migrated anchors, converted images)
- Post-audit status (`audit_after.is_valid`, remaining errors/warnings)
