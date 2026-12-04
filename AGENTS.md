# AGENTS.md — Repository Rules & Engineering Standards

This repository (`pingu-epubforge`) is a **public, MIT-licensed open-source Python library and CLI** intended for PyPI distribution. Its mission is to help independent authors, small creators, and e-reader users build, clean, optimize, and validate standards-compliant EPUB files.

All contributors — **both humans and AI agents** — MUST strictly follow every rule below.

---

## 1. Zero-Copyright & Data Hygiene Policy (NON-NEGOTIABLE)

1. **NEVER commit real books, manuscripts, PDFs, EPUBs, or copyrighted assets.**
   - Forbidden extensions anywhere in tracked files: `.epub`, `.pdf`, `.mobi`, `.azw3`, `.kfx`, `.cbz`, `.cbr`, `.fb2`.
   - NEVER use `git add -f` to bypass `.gitignore` for e-book files, large binaries, or local test folders.
2. **NEVER copy real book content into code, tests, docs, comments, or commits.**
   - Do not include titles, author/translator names, character names, prose excerpts, metadata, or real images from copyrighted works in `src/`, `tests/`, `docs/`, `README.md`, issues, PRs, or commit messages.
   - All examples and documentation must use generic placeholders (e.g., `book.epub`, `Chapter 1`, *Lorem ipsum*).
3. **Strict separation of manual testing vs. automated tests:**
   - **Manual testing with real local files** is allowed ONLY inside gitignored directories (`local_samples/`, `sandbox/`, `private_tests/`, `out/`). Never leave output artifacts in the repo root or `src/`.
   - **Automated tests (`tests/`)** MUST generate 100% synthetic EPUB/PDF fixtures programmatically at runtime (in `tmp_path` or memory) using synthetic text and Pillow-generated dummy images.
4. **Keep the repository binary-light:**
   - Pre-commit and CI reject files larger than `100 KB` and any forbidden e-book extensions.
   - `MANIFEST.in` and `pyproject.toml` must package only `src/pingu_epubforge` (plus `README.md` / `LICENSE` / `docs` as appropriate for sdist) so local artifacts can never leak into a PyPI release.

---

## 2. Python, Tooling & Environment Standards

1. **Always use `uv`** for environment creation, dependency management, running tools, tests, and builds:
   - `uv sync --all-groups`
   - `uv run pytest`
   - `uv run ruff check .` / `uv run ruff format --check .` (or `black`)
   - `uv run mypy src`
   - `uv run pre-commit run --all-files`
   - `uv build`
   - Never rely on global `pip` installs or unmanaged virtual environments.
   - Keep `uv.lock` gitignored (library convention).
2. **Python version compatibility:**
   - Minimum supported version: **Python 3.11** (`requires-python = ">=3.11"` in `pyproject.toml`).
   - `.python-version` is pinned to `3.11` so local testing catches compatibility regressions early.
   - Do NOT use syntax exclusive to Python 3.12+ (such as PEP 695 `type X = ...` or generic `def f[T](...)` syntax, or PEP 701 nested quotes in f-strings).
   - Configure `ruff` (`target-version = "py311"`) and `mypy` (`python_version = "3.11"`).
3. **Package layout & dynamic versioning:**
   - Use `src/` layout: `src/pingu_epubforge/`.
   - Build backend: `setuptools>=61.0` + `wheel` (`setuptools.build_meta`).
   - **Single source of truth for version:** `src/pingu_epubforge/__version__.py` containing `__version__ = "X.Y.Z"`, wired via:
     ```toml
     [project]
     dynamic = ["version"]

     [tool.setuptools.dynamic]
     version = {attr = "pingu_epubforge.__version__.__version__"}
     ```
   - Never hardcode the version string in `pyproject.toml` or duplicate it elsewhere.
4. **Cross-platform portability:**
   - Do NOT depend on OS-specific binaries like macOS `sips` in library code. Use cross-platform Python libraries (`Pillow`, `lxml`, `PyMuPDF`, `typer`, `rich`, stdlib `zipfile`/`unicodedata`).
5. **Pre-commit & Quality Gates:**
   - `pre-commit` is mandatory before committing (`uv run pre-commit install`).
   - All public functions and modules should have clear type annotations and docstrings.
   - Every bug fix or feature must include unit tests built on synthetic fixtures.
   - Keep `LICENSE` under MIT with full author name: `Angel Daniel Sanchez Castillo`.

---

## 3. Coding Principles for EPUB Safety

When transforming user EPUB files, **never destroy content silently**:

1. **Non-destructive by default:** Prefer writing to a new output path (`-o` / `<name>.fixed.epub`) unless the user explicitly passes `--in-place`.
2. **Strict EPUB packaging compliance:**
   - `mimetype` MUST be the very first entry in the ZIP archive, stored uncompressed (`ZIP_STORED`), with exact bytes `b"application/epub+zip"` (no trailing newline).
   - Never include OS junk files (`.DS_Store`, `__MACOSX/`, `Thumbs.db`, `._*`).
3. **Preserve navigation integrity:**
   - When removing decorative/repeated `<img>` wrapper elements (e.g., `<p id="page_12"><img .../></p>`), **preserve any `id` attribute** referenced by `toc.ncx` / `nav.xhtml` or internal links by migrating it to the next sibling element (or keeping a safe anchor).
4. **Audit before and after:**
   - Every mutating command should be able to validate that all manifest items, spine items, NCX/NAV targets, and internal `<img>`/`<a>` references resolve cleanly inside the resulting ZIP archive.
