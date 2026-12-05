"""CSS layout normalization for Word/Calibre EPUB typography defects.

Safely repairs common e-reader readability defects without altering prose text:
1. Unwraps Word/Calibre CSS-table bullet/dialogue blocks (``display: table`` with
   large left padding + ``display: table-row`` + ``display: table-cell``) into
   normal reflowable paragraphs with standard first-line indentation.
2. Clamps excessive whole-paragraph left margins/paddings (``>= 24pt`` / ``32px``)
   on regular body block classes while preserving semantic ``blockquote``, lists,
   tables, and footnotes.
3. Clamps excessive double/triple ``line-height`` (``>= 1.8``) to a comfortable
   reading line height (``1.45``).
"""

from __future__ import annotations

import re

from pingu_epubforge.core.epub_io import EpubArchive

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LENGTH_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(pt|px|em|rem|in|cm|mm|pc)?\s*$", re.I
)
_PROTECTED_TAGS = frozenset(
    {
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "td",
        "th",
        "caption",
        "blockquote",
        "ul",
        "ol",
        "li",
        "dl",
        "dd",
        "dt",
        "pre",
        "code",
        "figure",
        "figcaption",
    }
)
_PROTECTED_CLASS_KEYWORDS = (
    "blockquote",
    "quote",
    "epigraph",
    "footnote",
    "endnote",
    "verse",
    "poem",
    "table",
    "toc",
)
_TAG_TOKEN_RE = re.compile(r"(?:^|[\s>+~,])([a-zA-Z][a-zA-Z0-9_-]*)")

# Thresholds in points (1pt = 1/72in; 1em ≈ 12pt; 1px ≈ 0.75pt)
_TABLE_WRAPPER_INDENT_PT = 18.0
_BLOCK_INDENT_CLAMP_PT = 24.0
_MAX_PROSE_LINE_HEIGHT = 1.8
_NORMALIZED_LINE_HEIGHT = "1.45"


def _length_to_pt(raw_value: str) -> float | None:
    """Convert a CSS length token into approximate points (``pt``), or ``None``."""
    val = raw_value.strip().lower()
    if val.endswith("!important"):
        val = val[: -len("!important")].strip()
    match = _LENGTH_RE.match(val)
    if match is None:
        return None
    amount = float(match.group(1))
    unit = (match.group(2) or "").lower()
    if amount == 0.0:
        return 0.0
    if unit == "pt":
        return amount
    if unit == "px":
        return amount * 0.75
    if unit in {"em", "rem"}:
        return amount * 12.0
    if unit == "in":
        return amount * 72.0
    if unit == "cm":
        return amount * (72.0 / 2.54)
    if unit == "mm":
        return amount * (72.0 / 25.4)
    if unit == "pc":
        return amount * 12.0
    return None


def _is_protected_selector(selector: str) -> bool:
    """Return ``True`` when a CSS selector targets semantic tables/quotes/lists/footnotes."""
    lowered = selector.strip().lower()
    if not lowered or lowered.startswith("@"):
        return True
    for match in _TAG_TOKEN_RE.finditer(lowered):
        if match.group(1) in _PROTECTED_TAGS:
            return True
    return any(keyword in lowered for keyword in _PROTECTED_CLASS_KEYWORDS)


def _parse_declarations(body: str) -> list[tuple[str, str]]:
    """Parse CSS ``prop: value;`` declarations into an ordered list."""
    decls: list[tuple[str, str]] = []
    for chunk in body.split(";"):
        stripped = chunk.strip()
        if not stripped or ":" not in stripped:
            continue
        prop, val = stripped.split(":", 1)
        prop_clean = prop.strip().lower()
        val_clean = val.strip()
        if prop_clean and val_clean:
            decls.append((prop_clean, val_clean))
    return decls


def _format_declarations(decls: list[tuple[str, str]]) -> str:
    """Format parsed CSS declarations back into clean indented CSS."""
    return "\n" + "\n".join(f"  {prop}: {val};" for prop, val in decls) + "\n"


def _left_box_indent_pt(decls: list[tuple[str, str]], prop_prefix: str) -> float:
    """Return the effective left ``margin`` or ``padding`` in points for a rule."""
    left_pt = 0.0
    for prop, val in decls:
        if prop == f"{prop_prefix}-left":
            pt = _length_to_pt(val)
            if pt is not None:
                left_pt = pt
        elif prop == prop_prefix:
            clean_val = val.lower().replace("!important", "").strip()
            parts = clean_val.split()
            if len(parts) == 4:
                pt = _length_to_pt(parts[3])
                if pt is not None:
                    left_pt = pt
    return left_pt


def _zero_left_box_indent(
    decls: list[tuple[str, str]],
    prop_prefix: str,
    *,
    min_pt: float,
) -> tuple[list[tuple[str, str]], bool]:
    """Zero out excessive left ``margin`` or ``padding`` declarations (>= ``min_pt``)."""
    changed = False
    updated: list[tuple[str, str]] = []
    for prop, val in decls:
        if prop == f"{prop_prefix}-left":
            pt = _length_to_pt(val)
            if pt is not None and pt >= min_pt:
                updated.append((prop, "0"))
                changed = True
                continue
        elif prop == prop_prefix:
            has_important = "!important" in val.lower()
            clean_val = re.sub(r"!important", "", val, flags=re.IGNORECASE).strip()
            parts = clean_val.split()
            if len(parts) == 4:
                pt = _length_to_pt(parts[3])
                if pt is not None and pt >= min_pt:
                    parts[3] = "0"
                    suffix = " !important" if has_important else ""
                    updated.append((prop, " ".join(parts) + suffix))
                    changed = True
                    continue
        updated.append((prop, val))
    return updated, changed


def _clamp_line_height(decls: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], bool]:
    """Clamp excessive unitless (>= 1.8) or percentage (>= 180%) ``line-height`` values."""
    changed = False
    updated: list[tuple[str, str]] = []
    for prop, val in decls:
        if prop == "line-height":
            clean = re.sub(r"!important", "", val, flags=re.IGNORECASE).strip()
            clamped = False
            if clean.endswith("%"):
                try:
                    pct = float(clean[:-1].strip())
                    if pct >= _MAX_PROSE_LINE_HEIGHT * 100.0:
                        clamped = True
                except ValueError:
                    clamped = False
            else:
                try:
                    num = float(clean)
                    if num >= _MAX_PROSE_LINE_HEIGHT:
                        clamped = True
                except ValueError:
                    clamped = False
            if clamped:
                updated.append((prop, _NORMALIZED_LINE_HEIGHT))
                changed = True
                continue
        updated.append((prop, val))
    return updated, changed


def _scan_top_level_rules(css_text: str) -> list[tuple[int, int, str, str]]:
    """Locate top-level CSS rule blocks ``(start, end, selector, body)``.

    Nested ``@media`` / ``@supports`` blocks and comments are skipped safely so
    only direct selector blocks are inspected and rewritten.
    """
    masked = _CSS_COMMENT_RE.sub(lambda m: " " * len(m.group(0)), css_text)
    rules: list[tuple[int, int, str, str]] = []
    n = len(masked)
    i = 0

    while i < n:
        # Skip leading whitespace
        while i < n and masked[i].isspace():
            i += 1
        if i >= n:
            break

        rule_start = i
        # Scan until '{' or ';' (at-rules like @charset/@import end with ';')
        brace_pos = -1
        while i < n:
            ch = masked[i]
            if ch == "{":
                brace_pos = i
                break
            if ch == ";":
                i += 1
                break
            i += 1
        if brace_pos == -1:
            continue

        selector = masked[rule_start:brace_pos].strip()
        # Find matching closing brace
        depth = 1
        j = brace_pos + 1
        while j < n and depth > 0:
            if masked[j] == "{":
                depth += 1
            elif masked[j] == "}":
                depth -= 1
            j += 1
        rule_end = j
        body = masked[brace_pos + 1 : rule_end - 1]
        if not selector.startswith("@"):
            rules.append((rule_start, rule_end, selector, body))
        i = rule_end

    return rules


def normalize_css_layout(css_text: str) -> tuple[str, int]:
    """Normalize Word/Calibre CSS-table dialogues, giant indents, and double spacing.

    Returns:
        ``(updated_css_text, rules_modified_count)``.
    """
    rules = _scan_top_level_rules(css_text)
    if not rules:
        return css_text, 0

    # Pass 1: detect whether stylesheet uses Word/Calibre indented CSS-table wrappers
    has_indented_css_table = False
    for _, _, selector, body in rules:
        if _is_protected_selector(selector):
            continue
        decls = _parse_declarations(body)
        display_val = next((v.lower().split()[0] for p, v in decls if p == "display"), "")
        if display_val == "table":
            indent_pt = max(
                _left_box_indent_pt(decls, "padding"),
                _left_box_indent_pt(decls, "margin"),
            )
            if indent_pt >= _TABLE_WRAPPER_INDENT_PT:
                has_indented_css_table = True
                break

    # Pass 2: rewrite affected rules in-place by span offsets
    out_parts: list[str] = []
    cursor = 0
    modified_rules = 0

    for rule_start, rule_end, selector, body in rules:
        if _is_protected_selector(selector):
            continue

        decls = _parse_declarations(body)
        if not decls:
            continue

        rule_changed = False
        display_val = next((v.lower().split()[0] for p, v in decls if p == "display"), "")

        if has_indented_css_table:
            if display_val == "table":
                indent_pt = max(
                    _left_box_indent_pt(decls, "padding"),
                    _left_box_indent_pt(decls, "margin"),
                )
                if indent_pt >= _TABLE_WRAPPER_INDENT_PT:
                    decls = [("display", "block") if p == "display" else (p, v) for p, v in decls]
                    decls, _ = _zero_left_box_indent(
                        decls, "padding", min_pt=_TABLE_WRAPPER_INDENT_PT
                    )
                    decls, _ = _zero_left_box_indent(
                        decls, "margin", min_pt=_TABLE_WRAPPER_INDENT_PT
                    )
                    rule_changed = True
            elif display_val == "table-row":
                decls = [
                    (p, v)
                    for p, v in decls
                    if p not in {"display", "margin", "margin-left", "padding", "padding-left"}
                ]
                decls.insert(0, ("display", "block"))
                decls.append(("margin", "0 0 0.35em 0"))
                if not any(p == "text-indent" for p, _ in decls):
                    decls.append(("text-indent", "1.2em"))
                rule_changed = True
            elif display_val == "table-cell":
                decls = [("display", "inline") if p == "display" else (p, v) for p, v in decls]
                rule_changed = True

        # Clamp excessive left block indents (>= 24pt)
        decls, margin_changed = _zero_left_box_indent(
            decls, "margin", min_pt=_BLOCK_INDENT_CLAMP_PT
        )
        decls, padding_changed = _zero_left_box_indent(
            decls, "padding", min_pt=_BLOCK_INDENT_CLAMP_PT
        )
        if margin_changed or padding_changed:
            rule_changed = True

        # Clamp excessive double/triple line-height (>= 1.8)
        decls, lh_changed = _clamp_line_height(decls)
        if lh_changed:
            rule_changed = True

        if rule_changed:
            raw_selector = css_text[rule_start : css_text.index("{", rule_start)]
            out_parts.append(css_text[cursor:rule_start])
            out_parts.append(f"{raw_selector}{{{_format_declarations(decls)}}}")
            cursor = rule_end
            modified_rules += 1

    if modified_rules == 0:
        return css_text, 0

    out_parts.append(css_text[cursor:])
    return "".join(out_parts), modified_rules


def normalize_epub_layout(archive: EpubArchive) -> tuple[int, int]:
    """Normalize CSS layout defects across every stylesheet in ``archive``.

    Returns:
        ``(stylesheets_modified, total_rules_normalized)``.
    """
    files_modified = 0
    total_rules = 0

    for member in sorted(archive.files.keys()):
        if not member.lower().endswith(".css"):
            continue
        raw = archive.files[member]
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")

        updated_text, count = normalize_css_layout(text)
        if count > 0:
            archive.files[member] = updated_text.encode("utf-8")
            files_modified += 1
            total_rules += count

    return files_modified, total_rules
