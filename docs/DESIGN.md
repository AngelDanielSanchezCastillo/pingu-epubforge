# pingu-epubforge — Architecture & Implementation Blueprint

> **Purpose:** Modular Python library + CLI for creating, cleaning, compressing, validating, and repairing EPUB files so independent writers and readers can produce e-reader-ready (Kindle, Kobo, Apple Books) books reliably.

Read `AGENTS.md` before writing any code.

---

## 1. Project Identity & Packaging Spec

- **PyPI package / Repo name:** `pingu-epubforge`
- **Import package:** `pingu_epubforge` (`src/pingu_epubforge/`)
- **Author:** `Angel Daniel Sanchez Castillo` (`angeldaniel.sanchezcastillo@gmail.com`)
- **Repository:** `https://github.com/AngelDanielSanchezCastillo/pingu-epubforge`
- **License:** MIT (`LICENSE` with full author name)
- **Python support:** `requires-python = ">=3.11"` (`.python-version = 3.11`; CI matrix `3.11`, `3.12`, `3.13`, `3.14`)
- **Versioning:** Dynamic single source of truth in `src/pingu_epubforge/__version__.py` (`__version__ = "0.1.0"`)
- **CLI Entry Points (`[project.scripts]`):**
  - `pingu-epubforge = "pingu_epubforge.cli:app"`
  - `epubforge = "pingu_epubforge.cli:app"` (short convenience alias)
- **Dependency Groups (`uv`):**
  - Core runtime:
    - `typer>=0.12.0` (CLI + Rich output)
    - `pillow>=10.0.0` (cross-platform image inspection, alpha check, JPEG/PNG optimization)
    - `lxml>=5.0.0` (strict, fast XML/XHTML/OPF/NCX parsing & serialization)
  - Optional extra `[pdf]`:
    - `pymupdf>=1.24.0` (geometric PDF-to-EPUB extraction in Phase 4, keeping core install lightweight if user only needs EPUB tools)
  - `dev` group: `black`, `ruff`, `mypy>=1.0.0`, `pre-commit`, `build`, `twine`
  - `test` group: `pytest>=7.0.0`, `pytest-cov>=4.0.0`

---

## 2. Target Repository Layout

```text
pingu-epubforge/
├── .github/
│   └── workflows/
│       └── ci.yml                 # Lint, mypy, anti-ebook check, pytest matrix (3.11-3.14)
├── .gitignore                     # Python + uv.lock + macOS + anti-copyright-leak rules
├── .pre-commit-config.yaml        # ruff, black, mypy, maxkb=100, forbid-ebook-files hook
├── .python-version                # 3.11
├── AGENTS.md                      # Mandatory human & AI agent rules
├── LICENSE                        # MIT (Angel Daniel Sanchez Castillo)
├── MANIFEST.in                    # Explicit sdist includes + global-exclude ebooks/macOS
├── README.md                      # User docs, uvx/pip install, CLI examples
├── pyproject.toml                 # setuptools + dynamic version + uv dependency-groups
├── docs/
│   └── DESIGN.md                  # This architecture & roadmap document
├── src/
│   └── pingu_epubforge/
│       ├── __init__.py            # Public API exports + __version__
│       ├── __version__.py         # Single source of truth: __version__ = "0.1.0"
│       ├── cli.py                 # Typer CLI commands
│       ├── core/
│       │   ├── epub_io.py         # Safe unpack, inspect, standards-compliant EPUB zip writer
│       │   ├── models.py          # Dataclasses for AuditReport, Issue, ImageStats, etc.
│       │   └── xml_utils.py       # OPF, NCX, NAV, XHTML helpers (lxml)
│       ├── tools/
│       │   ├── auditor.py         # Full structural & Kindle-compatibility validator
│       │   ├── kindle_fixer.py    # Autofix for Kindle E999 & structural issues
│       │   ├── compressor.py      # Smart PNG->JPG compression & target-size optimizer
│       │   ├── cleaner.py         # Repeated margin/watermark image cleaner + TOC cleaner
│       │   └── pdf_converter.py   # Phase 4: Geometric PDF -> clean reflowable EPUB
│       └── py.typed               # PEP 561 marker
└── tests/
    ├── conftest.py                # Synthetic EPUB/PDF fixture builders (zero real books!)
    ├── test_epub_io.py
    ├── test_auditor.py
    ├── test_kindle_fixer.py
    ├── test_compressor.py
    ├── test_cleaner.py
    └── test_cli.py
```

---

## 3. Core Capabilities & Technical Findings to Implement

All features below are derived from real-world EPUB compatibility failures observed with Amazon Send to Kindle, Apple Books, and PDF-to-EPUB conversions.

### A. `inspect` / `audit` — EPUB Health & Kindle Compatibility Check
Validates an EPUB archive and outputs a structured report (terminal table + optional `--json`):
1. **Container & ZIP spec:**
   - First ZIP entry is `mimetype`, stored uncompressed (`ZIP_STORED`), exact bytes `application/epub+zip`.
   - `META-INF/container.xml` exists and points to a valid OPF file inside the ZIP.
   - No OS junk files (`.DS_Store`, `__MACOSX/`).
2. **Unicode & Filename Normalization (Kindle `E999` root cause #1):**
   - Detect exact byte-level mismatches between `content.opf` `href` entries and ZIP member names (common on macOS APFS where accented filenames like `ñ` are stored as NFD in the filesystem/ZIP while OPF uses NFC).
   - Flag non-ASCII filenames inside the EPUB container.
3. **Manifest, Spine & Navigation (`toc.ncx` / `nav.xhtml`) (Kindle `E999` root cause #2):**
   - Every manifest `href` exists in the ZIP (exact match, URL-decoded properly).
   - Every spine `idref` exists in the manifest.
   - Every `toc.ncx` `<content src="file#id">` target file and anchor ID exists.
   - Detect unmanifested orphan files in the ZIP.
4. **Internal References & Encoding:**
   - Every `<img src="...">` and internal `<a href="...">` resolves to an existing file (and anchor ID if `#...` is present).
   - Detect broken footnote back-links (`back_note_*` pointing to wrong chapter after chapter splits).
   - Verify XML well-formedness and explicit UTF-8 declaration (`<?xml version="1.0" encoding="utf-8"?>`) to prevent Send to Kindle ISO-8859-1 mojibake.
5. **Media & Artifact Summary:**
   - Total size, image count, PNG vs JPEG breakdown, duplicate images grouped by content hash (MD5/SHA-256) with reference counts and dimensions.

---

### B. `fix` — Kindle-Ready Structural Repair
Applies safe, deterministic repairs and re-packages as a compliant EPUB:
1. **Normalize non-ASCII / NFD filenames to safe ASCII** (e.g., `capitulo_año.html` → `capitulo_ano.html`) and update all references across `content.opf`, `toc.ncx`, `nav.xhtml`, HTML/XHTML, and CSS.
2. **Repair broken `toc.ncx` targets:**
   - If a `<content src="missing_file.html#some_id">` references a missing file but `#some_id` uniquely exists in another XHTML document in the EPUB, automatically re-point it to the actual file.
3. **Repair misaligned footnote back-links:**
   - Index all `id="..."` across HTML files; if an internal link `<a href="wrong.html#anchor">` misses its target in `wrong.html` but `#anchor` exists uniquely in `correct.html`, repair the `href`.
4. **Ensure UTF-8 XML declaration** on all XHTML/HTML files.
5. **Clean printed-PDF artifacts in `toc.ncx` (optional flag `--clean-toc`):**
   - Strip trailing dot leaders and printed page numbers (e.g., `Chapter 2 ........... 53` → `Chapter 2`).
6. **Standards-compliant re-packaging:**
   - Write `mimetype` first (`ZIP_STORED`), all remaining valid files with `ZIP_DEFLATED`, excluding hidden/OS metadata files.
   - Run `audit` automatically on the generated output to verify 0 critical errors.

---

### C. `compress` — Smart Image Optimizer (Target Size Mode)
Solves oversized EPUBs (>50 MB Send to Kindle / email limits) without sacrificing readability:
1. **Format conversion (`PNG` → `JPEG`):**
   - Inspect each PNG using Pillow; check whether alpha channel actually contains meaningful transparency (many exported PNGs declare RGBA with opaque pixels or uniform backgrounds).
   - Convert opaque/illustrative PNGs to JPEG at configurable quality (default `82`), avoiding filename collisions when `image-1.jpeg` already exists alongside `image-1.png` (e.g., use `.jpg` or collision-safe naming).
   - Optional max-dimension downscaling (e.g., `--max-height 2048`) suitable for e-ink displays.
2. **Target-size mode (`--max-mb 45`):**
   - Estimate/measure packaged EPUB size; if still above target, adaptively step down JPEG quality (with a safe floor, e.g. `65`) or max resolution until under target.
3. **Reference synchronization:**
   - Update all `<item href="..." media-type="image/jpeg"/>` in `content.opf` and all `<img src="...">` / CSS `url(...)` references, removing replaced source images cleanly.

---

### D. `clean` — Repeated Margin / Watermark Image Cleaner
Solves badly converted PDF-to-EPUB files where headers, footers, page borders, or logos were exported as inline `<img>` tags on every page (breaking reflow when changing font size):
1. **Hash-based duplicate detection:**
   - Compute SHA-256/MD5 for every image file in the EPUB (catches converters that emit 200 separate files `img-1_1.jpg` ... `img-200_1.jpg` with identical bytes!).
   - Also count multi-referenced single image files (`ref_count >= threshold`).
   - Group candidates by hash showing: copy count, total HTML references, dimensions (`WxH`), total wasted KB/MB.
2. **Dry-run preview mode (`--dry-run`):**
   - Print a clear summary table of repeated image groups (e.g., `Hash a1b2c3... | 150 copies | 200x150 | 2.1 MB`) so the user can verify before removing.
   - Optional `--min-repeats N` (default e.g. `5`) and optional `--max-area-ratio` safeguard so legitimate full-page illustrations are never accidentally deleted.
3. **Safe DOM cleanup with Anchor Preservation (CRITICAL):**
   - Remove matching `<img>` elements from XHTML files.
   - If the enclosing `<p>` or `<div>` becomes empty:
     - **Check for an `id` attribute (e.g., `<p id="page_9">`)!**
     - If present, **migrate `id="..."` to the next sibling element** (or wrap/preserve a non-breaking anchor if no sibling exists) so `toc.ncx` chapter jumps NEVER break.
     - Then remove the now-empty wrapper element.
   - Delete removed image files from the archive and remove their `<item>` entries from `content.opf`.

---

### E. `pdf2epub` (Phase 4) — Geometric PDF → Reflowable EPUB Converter
Designed specifically for digitally typeset novels/light novels (Word, Canva, InDesign exports):
1. **Margin crop zones:** Exclude recurring top/bottom/side margin regions (headers, footers, page numbers).
2. **Image classification:**
   - Discard images repeated across pages (same `xref` or content hash) or tiny decorative icons.
   - Keep full-page or large-area illustrations and place them in dedicated XHTML pages with clean CSS centering and page breaks.
3. **Paragraph reconstruction:** Merge hard-wrapped lines using bounding-box geometry (`y`-gaps, indentation, sentence-ending punctuation) without altering the author's wording.
4. **Chapter detection & TOC generation:** Detect headings via font size/weight and regex patterns (`Chapter`, `Capítulo`, `Prologue`, `Prólogo`, etc.) to split XHTML files cleanly and generate valid `content.opf` + `toc.ncx` + EPUB 3 `nav.xhtml`.

---

## 4. Guardrails to Configure in Phase 1

### `.pre-commit-config.yaml`
Must include:
1. `pre-commit/pre-commit-hooks`:
   - `check-yaml`, `check-toml`, `end-of-file-fixer`, `trailing-whitespace`, `check-merge-conflict`
   - `check-added-large-files` with `args: ["--maxkb=100"]`
2. `astral-sh/ruff-pre-commit` (`ruff` lint + `ruff-format`) and/or `psf/black`
3. Local `mypy` hook (`uv run mypy src`)
4. **Custom local hook `forbid-ebook-files`:**
   ```yaml
   - repo: local
     hooks:
       - id: forbid-ebook-files
         name: Block e-book and PDF files from being committed
         entry: "Forbidden e-book/PDF file detected. Never commit real books to this repo."
         language: fail
         files: (?i)\.(epub|pdf|mobi|azw3|kfx|cbz|cbr|fb2)$
   ```

### `.github/workflows/ci.yml`
Runs on every push & PR:
1. Check no forbidden e-book extensions exist in the git tree.
2. `uv run ruff check .` & `uv run black --check .` (or `ruff format --check .`)
3. `uv run mypy src`
4. `uv run pytest --cov=pingu_epubforge` across Python `["3.11", "3.12", "3.13", "3.14"]`

---

## 5. Phased Implementation Roadmap

- **Phase 1 — Foundation & Guardrails:**
  - `pyproject.toml`, `MANIFEST.in`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`, `src/pingu_epubforge/__version__.py`, `src/pingu_epubforge/__init__.py`, synthetic test fixture generator in `tests/conftest.py`.
  - Verify `uv sync --all-groups`, `uv run pre-commit run --all-files`, `uv run pytest`, `uv build`.
- **Phase 2 — Core EPUB Engine (`inspect`, `fix`, `compress`):**
  - Implement `epub_io.py`, `auditor.py`, `kindle_fixer.py`, `compressor.py`, and CLI commands.
  - Full unit test coverage using synthetic broken EPUBs (NFD filenames, missing NCX targets, broken footnotes, oversized PNGs).
- **Phase 3 — Artifact Cleaner (`clean`):**
  - Implement hash-based repeated image detection, `--dry-run` report, anchor-preserving DOM cleanup, and TOC dot-leader cleanup.
  - Synthetic tests covering repeated images wrapped in `<p id="page_X">` referenced by `toc.ncx`.
  - Combined convenience command: `pingu-epubforge forge book.epub --max-mb 45 --clean-repeated --fix-kindle`.
- **Phase 4 — Geometric `pdf2epub` & PyPI Release (`0.1.0`):**
  - Optional `[pdf]` extra with `PyMuPDF`, geometric extraction pipeline, docs, README polish, and first PyPI publish via `uv build` + `twine`.
