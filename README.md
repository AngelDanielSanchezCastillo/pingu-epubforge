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

## Use with an AI Assistant (No Coding Required)

You do **not** need to memorize terminal commands to use `pingu-epubforge`. Once connected to an AI assistant via **MCP** (Model Context Protocol), you can simply ask in plain language to inspect, fix, compress, clean, edit metadata, or convert a PDF to EPUB. Everything runs **100% locally on your computer** (your books are never uploaded anywhere, and the server starts and stops automatically with your AI app).

### Step 1 — Install `uv` (one-time setup)

`uv` downloads Python and `pingu-epubforge` automatically on demand so you never have to manage virtual environments:

- **macOS / Linux** (paste into Terminal):
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **Windows** (paste into PowerShell):
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

Restart your terminal / AI app after installing `uv`.

### Step 2 — Connect `pingu-epubforge` to your AI app

Choose the app you use (replace `pingu-epubforge[all]` with `pingu-epubforge[mcp]` if you do not need PDF conversion):

#### OpenCode
Add the `mcp` block to `~/.config/opencode/opencode.json` (or `opencode.json` in a folder), restart OpenCode, and run `/mcps` to confirm it is connected:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "pingu-epubforge": {
      "enabled": true,
      "type": "local",
      "command": ["uvx", "--from", "pingu-epubforge[all]", "pingu-epubforge-mcp"]
    }
  }
}
```

#### Visual Studio Code (Copilot Chat)
**Easiest way (no JSON editing):**
1. Press `Cmd+Shift+P` (macOS) or `Ctrl+Shift+P` (Windows/Linux).
2. Type and select **`MCP: Add Server`**.
3. Choose **`Command (stdio)`**.
4. Enter: `uvx --from pingu-epubforge[all] pingu-epubforge-mcp`
5. Name it `pingu-epubforge` and choose **Global** (available everywhere) or **Workspace**.

Or save `.vscode/mcp.json` manually:

```json
{
  "servers": {
    "pingu-epubforge": {
      "command": "uvx",
      "args": ["--from", "pingu-epubforge[all]", "pingu-epubforge-mcp"]
    }
  }
}
```

#### Claude Desktop, Gemini CLI, Cursor, or Antigravity
Add this block to your client's MCP config file (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS, `%APPDATA%\Claude\claude_desktop_config.json` on Windows, `~/.gemini/settings.json` for Gemini CLI, or `.cursor/mcp.json` for Cursor) and restart the app:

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

### Step 3 — Ask your AI assistant in plain language

Once connected, open a chat in your AI app and ask things like:

- *"Inspect `/path/to/book.epub` and tell me if it has any Kindle compatibility problems."*
- *"Prepare `/path/to/book.epub` for Send to Kindle: compress it under 45 MB, clean the table of contents, and fix excessive dialogue indentation."*
- *"Check `/path/to/book.epub` for repeated watermark images (preview first before removing)."*
- *"Convert `/path/to/manuscript.pdf` into an EPUB in Spanish using `/path/to/cover.png` as the cover."*
- *"Update the title, author, and series metadata of `/path/to/book.epub`."*

All operations are **non-destructive by default** (your original file stays untouched unless you explicitly ask to overwrite it).

Exposed MCP tools: `inspect_epub`, `fix_epub`, `compress_epub`, `clean_epub` (defaults to `dry_run=True`), `forge_epub`, `convert_pdf_to_epub`, `get_epub_metadata`, and `update_epub_metadata`.

### Alternative: Agent Skill (`SKILL.md`) — Zero Extra Dependencies

For terminal-capable agents (**Antigravity**, **Claude Code**, **Codex**, **Cursor**, **Gemini CLI**, **OpenCode**), this repository also includes a ready-to-use Agent Skill at [`.agents/skills/pingu-epubforge/SKILL.md`](.agents/skills/pingu-epubforge/SKILL.md). It guides the agent through the safe CLI workflow (`inspect --json` → `clean --dry-run --json` → `forge --json` → verify `audit_after.is_valid`) using `uvx pingu-epubforge`.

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
