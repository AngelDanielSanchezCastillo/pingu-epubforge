# pingu-epubforge

**Modular Python library and CLI for inspecting, repairing, compressing, cleaning, and building standards-compliant EPUB files.**

Designed for independent authors, small creators, and e-reader users who want reliable books on Kindle (Send to Kindle), Kobo, and Apple Books without silent content loss.

---

## Features

- **`inspect` / `audit`** — Deep structural and Kindle-compatibility validator:
  - Enforces EPUB ZIP packaging (`mimetype` first, uncompressed `ZIP_STORED`, exact bytes `application/epub+zip`, no `.DS_Store` / `__MACOSX/`).
  - Detects Unicode NFC vs. NFD filename mismatches (a common Send to Kindle `E999` root cause) and non-ASCII filenames.
  - Verifies manifest, spine, `toc.ncx`, EPUB 3 `nav.xhtml`, internal `<img>` / `<a>` targets, footnote back-links, XML well-formedness, and UTF-8 XML declarations.
  - Summarizes archive size, PNG/JPEG counts, real alpha transparency, and SHA-256 duplicate image groups.
- **`fix`** — Safe, deterministic structural repair:
  - Normalizes non-ASCII / NFD filenames to collision-safe ASCII and updates all OPF, NCX, NAV, XHTML, and CSS `url(...)` references.
  - Automatically repairs broken `toc.ncx` / `nav.xhtml` targets and misaligned footnote back-links when the anchor ID exists uniquely in another chapter.
  - Adds explicit `<?xml version="1.0" encoding="utf-8"?>` declarations, repairs malformed HTML4 tags, normalizes book covers to the standard `1600x2560` (`1:1.6`) Kindle/Apple Books proportion (configurable via `--cover-size WxH` or `--cover-size keep`), and optionally strips printed-PDF dot leaders (`--clean-toc`).
  - Re-packages non-destructively (`book.fixed.epub` by default) and audits the output automatically.
- **`compress`** — Smart image optimizer with target-size mode:
  - Inspects PNG alpha channels with Pillow: converts opaque PNGs (RGB or opaque RGBA) to collision-safe JPEGs while preserving genuinely transparent PNGs by default.
  - Supports proportional downscaling (`--max-width`, `--max-height`) and adaptive `--max-mb` target-size mode without multi-generation JPEG loss.
- **`clean`** — Repeated margin/watermark image cleaner:
  - Detects duplicate image payloads by SHA-256 (both repeated copies and single heavily referenced assets), with `--dry-run` preview and `--max-area-ratio` safeguard to protect full-page illustrations.
  - **Anchor-preserving DOM cleanup:** when removing empty wrappers like `<p id="page_12"><img .../></p>`, migrates the `id` attribute to the next sibling (or keeps a lightweight anchor) so `toc.ncx` chapter jumps never break.
- **`metadata`** — View or edit Dublin Core and series metadata (`--title`, `--author`, `--lang`, `--publisher`, `--date`, `--description`, `--subject`, `--series`, `--series-index`, `--identifier`) non-destructively while keeping unspecified fields intact and syncing `toc.ncx` `<docTitle>`.
- **`forge`** — One-command pipeline (`clean` → `fix` → `compress` + optional metadata overrides) with atomic output and automatic post-audit.
- **`pdf2epub`** *(optional `[pdf]` extra)* — Geometric PDF → reflowable EPUB converter:
  - Flexible cover resolution: supports `--cover-image <file>` (JPG, PNG, WebP, TIFF, BMP, GIF → JPEG), automatic sidecar detection next to the PDF (`manuscript.pdf` + `manuscript.tiff`), explicit `--cover-page N` (validating an image exists on that page), or automatic detection across the first 5 front-matter pages (`--cover-search-pages`), normalized to `1600x2560` (`1:1.6`) or custom `--cover-size` / `keep` / `--no-cover`.
  - Renders dedicated illustration pages in centered full-page SVG wrappers so facing pages align cleanly in Apple Books & Kindle: gently fits near-standard portrait art (`--fit-illustrations`, opt out via `--no-fit-illustrations`) and keeps horizontal/landscape art uncropped and centered.
  - Crops running header/footer margin zones, filters repeated logos and tiny icons, reconstructs wrapped paragraphs, detects chapters, and generates valid EPUB 2 + EPUB 3 navigation.

---

## Installation

Requires **Python 3.11+**.

### With `uv` (recommended)

```bash
# Run directly without installing globally
uvx pingu-epubforge --help

# Add to a project (core EPUB tools)
uv add pingu-epubforge

# With optional geometric PDF-to-EPUB support (PyMuPDF)
uv add "pingu-epubforge[pdf]"

# With optional MCP 2.0 server support (for Claude Desktop, Antigravity, Cursor, etc.)
uv add "pingu-epubforge[mcp]"

# Everything (PDF + MCP)
uv add "pingu-epubforge[all]"
```

### With `pip`

```bash
pip install pingu-epubforge
# Optional extras:
pip install "pingu-epubforge[pdf]"
pip install "pingu-epubforge[mcp]"
pip install "pingu-epubforge[all]"
```

Both `pingu-epubforge` and the short alias `epubforge` are installed as CLI commands (plus `pingu-epubforge-mcp` for the optional MCP server).

---

## CLI Quickstart

All mutating commands are **non-destructive by default** (writing `<name>.fixed.epub`, `<name>.compressed.epub`, `<name>.cleaned.epub`, or `<name>.forged.epub`). Pass `-o output.epub` for a custom destination or `--in-place` to overwrite atomically. Every command also supports `--json` for scripting and CI pipelines.

```bash
# 1. Inspect an EPUB for structural & Send to Kindle issues
pingu-epubforge inspect book.epub
pingu-epubforge inspect book.epub --json

# 2. Repair Kindle E999 filename/navigation/encoding issues, TOC dot leaders, and Word/Calibre indents
pingu-epubforge fix book.epub --clean-toc --normalize-layout

# 3. Compress opaque PNGs to JPEG and fit under 45 MB (Send to Kindle limit)
pingu-epubforge compress book.epub --max-mb 45 --max-height 2048

# 4. Preview and remove repeated margin/watermark images safely
pingu-epubforge clean book.epub --dry-run
pingu-epubforge clean book.epub --min-repeats 5

# 5. All-in-one pipeline: clean + fix + compress
pingu-epubforge forge book.epub --max-mb 45 --clean-repeated --fix-kindle --clean-toc

# 6. View or edit EPUB metadata (unspecified fields stay untouched)
pingu-epubforge metadata book.epub
pingu-epubforge metadata book.epub --title "Book Title" --author "Author Name" --series "My Series" --series-index 1

# 7. Convert a digitally typeset PDF into a reflowable EPUB (requires [pdf] extra)
pingu-epubforge pdf2epub manuscript.pdf -o book.epub --title "Chapter Collection" --author "Author Name" --lang en
```

---

## Python Library Usage

```python
from pingu_epubforge import audit_epub, clean_epub, compress_epub, fix_epub, forge_epub

report = audit_epub("book.epub")
print(report.is_valid, len(report.errors), len(report.warnings))

fixed = fix_epub("book.epub", clean_toc=True)
print("Fixed output:", fixed.output_path, "valid:", fixed.audit_after.is_valid)

cleaned = clean_epub("book.epub", dry_run=True, min_repeats=5)
print("Repeated image groups found:", len(cleaned.candidates))

forged = forge_epub(
    "book.epub",
    clean_repeated=True,
    fix_kindle=True,
    max_mb=45.0,
)
print(f"Saved {forged.saved_percent:.1f}% -> {forged.output_path}")
```

---

## AI Agents: Agent Skill & MCP 2.0 Server

Non-technical readers and authors can let an AI assistant operate `pingu-epubforge` on their behalf in two ways:

### 1. Agent Skill (`SKILL.md`) — Zero Extra Dependencies

For terminal-capable agents (**Antigravity**, **Claude Code**, **Codex**, **Cursor**, **Gemini CLI**), this repository includes a ready-to-use skill at [`.agents/skills/pingu-epubforge/SKILL.md`](.agents/skills/pingu-epubforge/SKILL.md).

It teaches the agent the safe workflow (`inspect --json` → `clean --dry-run --json` → `forge --json` → verify `audit_after.is_valid`) using `uvx pingu-epubforge` with progressive disclosure and zero background processes.

### 2. MCP 2.0 Stdio Server (`[mcp]` extra)

For desktop AI apps without shell access (such as **Claude Desktop**) or any MCP-compatible client, add `pingu-epubforge-mcp` to your `mcp_config.json` / Claude Desktop config. It runs **on-demand over `stdio`** (no open network ports; starts and exits automatically with your client app):

```json
{
  "mcpServers": {
    "pingu-epubforge": {
      "command": "uvx",
      "args": ["--from", "pingu-epubforge[all]", "pingu-epubforge-mcp"]
    }
  }
}
```

Use `"pingu-epubforge[mcp]"` instead of `"[all]"` if you only need the EPUB tools without `PyMuPDF`.

Exposed MCP tools: `inspect_epub`, `fix_epub`, `compress_epub`, `clean_epub` (defaults to `dry_run=True`), `forge_epub`, `convert_pdf_to_epub`, `get_epub_metadata`, and `update_epub_metadata`.

---

## Development

This repository uses [`uv`](https://docs.astral.sh/uv/) and `pre-commit`:

```bash
uv sync --all-groups --all-extras
uv run pre-commit install
uv run pre-commit run --all-files
uv run pytest --cov=pingu_epubforge --cov-report=term-missing
uv run mypy src
uv build
```

All automated tests generate 100% synthetic EPUB and PDF fixtures programmatically at runtime. Never commit real books, manuscripts, or copyrighted files.

---

## License

MIT License — Copyright (c) 2026 Angel Daniel Sanchez Castillo. See [LICENSE](LICENSE).
