"""Shared text heuristics for detecting repeated running headers, footers, and page numbers.

Designed with strict safety guardrails so legitimate prose, dialogue, scene dividers
(e.g. ``* * *``), and real chapter headings are never stripped silently.
"""

from __future__ import annotations

import re
import unicodedata

from pingu_epubforge.core.toc_utils import is_toc_entry_line

_WHITESPACE_RE = re.compile(r"\s+")
_DIGITS_RE = re.compile(r"\d+")

# Explicit labeled page numbers: "Página 12", "Pág. 12 de 240", "Page 12 of 300", "p. 12"
_LABELED_PAGE_NUM_RE = re.compile(
    r"^[\-\–\—\|\·\[\(\s]*"
    r"(?:p[áa]gina|p[áa]g\.?|page|pg\.?|p\.|pp\.)\s*"
    r"(?P<num>\d{1,4})"
    r"(?:\s*(?:/|de|of)\s*\d{1,4})?"
    r"[\-\–\—\|\·\]\)\s]*$",
    re.IGNORECASE,
)

# Decorated numeric page numbers: "- 12 -", "— 12 —", "[ 12 ]", "| 12 |", "· 12 ·"
_DECORATED_PAGE_NUM_RE = re.compile(
    r"^(?:"
    r"[\-\–\—]\s*(?P<d1>\d{1,4})\s*[\-\–\—]|"
    r"\[\s*(?P<d2>\d{1,4})\s*\]|"
    r"\(\s*(?P<d3>\d{1,4})\s*\)|"
    r"\|\s*(?P<d4>\d{1,4})\s*\||"
    r"[\·•]\s*(?P<d5>\d{1,4})\s*[\·•]"
    r")$"
)

# Fraction page numbers: "12 / 240", "12/240"
_FRACTION_PAGE_NUM_RE = re.compile(r"^(?P<num>\d{1,4})\s*/\s*(?P<den>\d{1,4})$")

# Bare Arabic integer: "12"
_BARE_INT_RE = re.compile(r"^(?P<num>\d{1,4})$")

# Structural heading prefixes that must NEVER be collapsed into generic "chapter #" templates
# inside EPUB body cleaning (where chapter headings sometimes live in <p> elements).
_STRUCTURAL_HEADING_PREFIX_RE = re.compile(
    r"^(?:chapter|cap[íi]tulo|cap\.?|part|parte|book|libro|act|acto|"
    r"volume|volumen|vol\.?|section|secci[óo]n|unit|unidad|lesson|lecci[óo]n|"
    r"module|m[óo]dulo|appendix|ap[ée]ndice|prologue|pr[óo]logo|epilogue|ep[íi]logo|"
    r"interlude|interludio|afterword|postfacio|preface|prefacio|"
    r"introduction|introducci[óo]n|extra)\b",
    re.IGNORECASE,
)

# Header/footer with leading or trailing page number separated by spacing or delimiter:
# e.g. "My Book Title   12", "12 | My Book Title", "Chapter Title - 45"
_BORDER_NUMBER_WITH_TEXT_RE = re.compile(
    r"^(?:(?:\d{1,4})\s*[\|\-\–\—\·•:]?\s+\S.{2,90}|.{3,90}\s+[\|\-\–\—\·•:]?\s*(?:\d{1,4}))$"
)

_DIALOGUE_START_CHARS = ("—", "–", "-", '"', "“", "”", "«", "»", "¿", "¡", "'", "‘")
_PROSE_END_CHARS = ("?", "!", ",", ";", ":")


def normalize_running_text(text: str, *, collapse_digits: bool = True) -> str:
    """Normalize a candidate header/footer string for cross-page pattern clustering."""
    collapsed = _WHITESPACE_RE.sub(" ", text).strip()
    if not collapsed:
        return ""
    decomposed = unicodedata.normalize("NFKD", collapsed)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    lowered = stripped.casefold()
    if collapse_digits:
        return _DIGITS_RE.sub("#", lowered)
    return lowered


def parse_bare_page_number(text: str) -> int | None:
    """Return the integer value if ``text`` is strictly a 1-to-4-digit integer, else ``None``."""
    match = _BARE_INT_RE.match(text.strip())
    if match is None:
        return None
    val = int(match.group("num"))
    return val if 1 <= val <= 9999 else None


def is_explicit_page_number(text: str) -> bool:
    """Return ``True`` for unambiguous formatted page numbers (safe in PDF and EPUB).

    Matches labels like ``Página 12``, ``Page 12 of 200``, ``p. 12``, decorated forms
    like ``- 12 -`` or ``[12]``, and fractions like ``12 / 240`` (where ``1 <= num <= den``
    and ``den >= 5``).
    """
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    if not cleaned or len(cleaned) > 40:
        return False

    labeled = _LABELED_PAGE_NUM_RE.match(cleaned)
    if labeled is not None:
        num = int(labeled.group("num"))
        return 1 <= num <= 9999

    decorated = _DECORATED_PAGE_NUM_RE.match(cleaned)
    if decorated is not None:
        raw_num = next(g for g in decorated.groups() if g is not None)
        num = int(raw_num)
        return 1 <= num <= 9999

    frac = _FRACTION_PAGE_NUM_RE.match(cleaned)
    if frac is not None:
        num = int(frac.group("num"))
        den = int(frac.group("den"))
        return 1 <= num <= den and den >= 5

    return False


def is_pdf_margin_page_number(text: str, *, page_count: int) -> bool:
    """Return ``True`` if a line inside a PDF top/bottom margin band is a page number."""
    if is_explicit_page_number(text):
        return True
    bare = parse_bare_page_number(text)
    if bare is None:
        return False
    # Guard against copyright years (e.g. "2024") in short PDFs while allowing offset numbering.
    max_plausible = max(page_count + 80, 999)
    if bare > max_plausible:
        return False
    return not (1900 <= bare <= 2099 and page_count < 1500)


def is_long_symbol_noise(text: str) -> bool:
    """Return ``True`` for long non-alphabetic watermark/barcode/border noise strings.

    Protects short scene dividers (``* * *``, ``***``, ``---``) by requiring at least
    12 characters and fewer than 20% alphabetic characters.
    """
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    if len(cleaned) < 12:
        return False
    alpha_count = sum(1 for ch in cleaned if ch.isalpha())
    return (alpha_count / len(cleaned)) < 0.20


def is_safe_running_header_text(text: str, *, for_epub_body: bool = False) -> bool:
    """Return ``True`` if ``text`` passes safety guardrails for a running header/footer.

    Protects:
    - Scene dividers / ornaments without alphabetic characters (``* * *``, ``***``, ``---``)
    - Dialogue lines (starting with em-dash, quotes, ``¿``, ``¡``)
    - Exclamations, questions, and mid-sentence fragments
    - Printed TOC leader lines (handled separately by ``toc_utils``)
    """
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    if len(cleaned) < 2 or len(cleaned) > 120:
        return False
    if not any(ch.isalpha() for ch in cleaned):
        return False
    if cleaned.startswith(_DIALOGUE_START_CHARS):
        return False
    if cleaned.endswith(_PROSE_END_CHARS):
        return False
    if "?" in cleaned or "!" in cleaned or "¿" in cleaned or "¡" in cleaned:
        return False
    words = cleaned.split()
    if len(words) > 18:
        return False
    if is_toc_entry_line(cleaned):
        return False

    if for_epub_body:
        # Extra conservative inside EPUB body (no geometric Y margin coordinates):
        # avoid single short words and full prose sentences ending with a period.
        if len(words) < 2 and len(cleaned) < 10:
            return False
        if cleaned.endswith(".") and len(words) >= 4:
            return False
    return True


def epub_header_cluster_key(text: str) -> str | None:
    """Compute a safe clustering key for repeated EPUB running header/footer paragraphs.

    - Never collapses bare structural headings (like ``Chapter 1`` / ``Capítulo 2``) into a
      wildcard ``chapter #`` pattern, so distinct chapters stored as ``<p>`` are never
      mistaken for a repeated header.
    - Collapses digits to ``#`` only when the text carries a leading/trailing page number
      alongside header text (e.g. ``"My Book Title   12"`` -> ``"my book title #"``).
    - Catches long repeated non-alphabetic watermark/barcode noise strings (``len >= 12``)
      while keeping short scene dividers (``* * *``, ``***``) untouched.
    - Otherwise uses exact normalized text (e.g. identical running header repeated 10+ times).
    """
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    if is_long_symbol_noise(cleaned):
        return f"sym:{cleaned}"
    if not is_safe_running_header_text(cleaned, for_epub_body=True):
        return None

    has_digits = any(ch.isdigit() for ch in cleaned)
    if has_digits:
        if _BORDER_NUMBER_WITH_TEXT_RE.match(cleaned) and not (
            _STRUCTURAL_HEADING_PREFIX_RE.match(cleaned) and len(cleaned.split()) <= 3
        ):
            return f"tpl:{normalize_running_text(cleaned, collapse_digits=True)}"
        # Exact literal match (protects "Chapter 1" vs "Chapter 2", while still catching
        # identical "Chapter 1: Intro" stamped 15 times identically on every page of Chapter 1).
        return f"lit:{normalize_running_text(cleaned, collapse_digits=False)}"

    return f"lit:{normalize_running_text(cleaned, collapse_digits=False)}"


def is_structural_heading_like(text: str) -> bool:
    """Return ``True`` if ``text`` starts with a chapter/section heading keyword."""
    return bool(_STRUCTURAL_HEADING_PREFIX_RE.match(text.strip()))
