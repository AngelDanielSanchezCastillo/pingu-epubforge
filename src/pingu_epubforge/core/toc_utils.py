"""Inline printed Table of Contents detection, chapter matching, and XHTML rendering."""

from __future__ import annotations

import posixpath
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from xml.sax.saxutils import escape

from lxml import etree

from pingu_epubforge.core.epub_io import EpubArchive
from pingu_epubforge.core.models import TocPageMode
from pingu_epubforge.core.xml_utils import (
    OPF_NS,
    XHTML_NS,
    clean_toc_label,
    is_external_href,
    is_xhtml_media_type,
    local_name,
    make_relative_href,
    parse_opf,
    parse_xml_lenient,
    resolve_epub_path,
    serialize_xml_utf8,
)

FRONTMATTER_CSS = """\
.title-page {
  text-align: center;
  margin-top: 20%;
  margin-top: 25vh;
  margin-bottom: 2em;
}
.title-page h1.book-title {
  font-size: 1.9em;
  line-height: 1.25;
  margin: 0 0 0.7em 0;
}
.title-page h1.book-title.title-italic {
  font-style: italic;
}
.title-page h1.book-title.title-regular {
  font-weight: normal;
}
.title-page h1.book-title.tracked {
  letter-spacing: 0.22em;
}
.title-page p.book-subtitle {
  font-size: 1.15em;
  text-indent: 0;
  margin: 0 0 1.2em 0;
}
.title-page p.book-author {
  font-size: 1.1em;
  text-indent: 0;
  margin: 1.2em 0 0.4em 0;
}
.title-page p.book-series {
  font-size: 0.95em;
  font-style: italic;
  text-indent: 0;
  margin: 0.4em 0 0 0;
}
ol.inline-toc {
  list-style: none;
  padding-left: 0;
  margin: 0.8em 0 1.2em 0;
}
ol.inline-toc li {
  margin: 0.4em 0;
  text-indent: 0;
}
"""

_TOC_TITLE_BY_LANG: dict[str, str] = {
    "es": "Contenido",
    "en": "Contents",
    "fr": "Table des matières",
    "pt": "Sumário",
    "de": "Inhalt",
    "it": "Indice",
    "ja": "目次",
}

# Valid Roman numeral pattern (1..399, e.g. i..cccxcix) to avoid matching arbitrary letters.
_ROMAN_RE = re.compile(
    r"^(?=[ivxlcdm]+$)c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$",
    re.IGNORECASE,
)

# Dot/dash/underscore/ellipsis leader patterns used in printed tables of contents.
_STRONG_LEADER_PAT = (
    r"(?:\.{4,}|(?:\.\s+){3,}\.?|…{2,}|·{4,}|_{4,}|(?:-\s*){4,}|(?:–\s*){3,}|(?:—\s*){3,})"
)
_LINE_LEADER_PAT = (
    r"(?:\.{3,}|(?:\.\s+){2,}\.?|…{2,}|·{3,}|_{3,}|(?:-\s*){3,}|(?:–\s*){3,}|(?:—\s*){3,})"
)
_PAGE_NUM_PAT = r"(?:[0-9]{1,4}|[ivxlcdm]{1,6})"

_TOC_LINE_RE = re.compile(
    rf"^(?P<label>.+?)\s*(?P<leader>{_LINE_LEADER_PAT})\s*(?P<page>{_PAGE_NUM_PAT})\s*$",
    re.IGNORECASE,
)
_FLATTENED_LEADER_RE = re.compile(
    rf"\s*(?P<leader>{_STRONG_LEADER_PAT})\s*(?P<page>{_PAGE_NUM_PAT})(?=\s|$)",
    re.IGNORECASE,
)

_INLINE_TOC_HEADING_RE = re.compile(
    r"^(?:contenido|contenidos|[íi]ndice(?:\s+general)?|tabla\s+de\s+contenidos?|"
    r"table\s+of\s+contents|contents|sumario)\s*:?$",
    re.IGNORECASE,
)
_LEADING_TOC_HEADING_RE = re.compile(
    r"^(?P<heading>contenido|contenidos|[íi]ndice(?:\s+general)?|tabla\s+de\s+contenidos?|"
    r"table\s+of\s+contents|contents|sumario)(?:\s*:\s*|\s+)(?P<rest>.+)$",
    re.IGNORECASE,
)

_DIALOGUE_START_CHARS = ("—", "–", "-", '"', "“", "”", "«", "»", "¿", "¡", "'", "‘")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_SECTION_KIND_ALIASES: dict[str, str] = {
    "chapter": "chapter",
    "capitulo": "chapter",
    "cap": "chapter",
    "part": "part",
    "parte": "part",
    "book": "book",
    "libro": "book",
    "act": "act",
    "acto": "act",
    "volume": "volume",
    "volumen": "volume",
    "vol": "volume",
    "prologue": "prologue",
    "prologo": "prologue",
    "epilogue": "epilogue",
    "epilogo": "epilogue",
    "interlude": "interlude",
    "interludio": "interlude",
    "afterword": "afterword",
    "postfacio": "afterword",
    "preface": "preface",
    "prefacio": "preface",
    "appendix": "appendix",
    "apendice": "appendix",
    "introduction": "introduction",
    "introduccion": "introduction",
    "extra": "extra",
}
_NUMBERED_KINDS = frozenset({"chapter", "part", "book", "act", "volume"})


@dataclass(frozen=True)
class InlineTocEntry:
    """Single cleaned entry parsed from a printed Table of Contents."""

    label: str
    page_label: str | None = None
    href: str | None = None


@dataclass(frozen=True)
class ChapterTarget:
    """Real chapter destination inside an EPUB for inline TOC linking."""

    title: str
    href: str
    anchor_id: str | None = None


def is_inline_toc_heading(text: str) -> bool:
    """Return ``True`` if ``text`` is a standalone printed-TOC heading (e.g. ``Contenido``)."""
    return bool(_INLINE_TOC_HEADING_RE.match(text.strip()))


def _is_valid_page_token(token: str) -> bool:
    """Return ``True`` if ``token`` is a plausible printed page number (Arabic or Roman)."""
    cleaned = token.strip()
    if not cleaned:
        return False
    if cleaned.isdigit():
        num = int(cleaned)
        return 1 <= num <= 9999
    return bool(_ROMAN_RE.match(cleaned)) and len(cleaned) <= 6


def _is_plausible_toc_label(label: str) -> bool:
    """Return ``True`` if ``label`` looks like a TOC title rather than prose or dialogue."""
    cleaned = label.strip()
    if len(cleaned) < 2 or len(cleaned) > 140:
        return False
    if cleaned.startswith(_DIALOGUE_START_CHARS):
        return False
    if "?" in cleaned or "!" in cleaned or "¿" in cleaned or "¡" in cleaned:
        return False
    if not any(ch.isalpha() for ch in cleaned):
        return False
    return len(cleaned.split()) <= 18


def parse_toc_entry_line(text: str) -> InlineTocEntry | None:
    """Parse a single printed-TOC line (``Title ....... 12``) into an :class:`InlineTocEntry`.

    Returns ``None`` when ``text`` does not safely match a printed TOC entry.
    """
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 260:
        return None
    match = _TOC_LINE_RE.match(cleaned)
    if match is None:
        return None

    label = match.group("label").strip()
    leader = match.group("leader")
    page = match.group("page").strip()

    if not _is_valid_page_token(page):
        return None
    # Guard against 3-dot prose ellipses like "Wait... I" by requiring digits for 3-dot leaders.
    if leader == "..." and not page.isdigit():
        return None
    if not _is_plausible_toc_label(label):
        return None

    return InlineTocEntry(label=label, page_label=page)


def is_toc_entry_line(text: str) -> bool:
    """Return ``True`` if ``text`` is a printed-TOC entry line with leader and page number."""
    return parse_toc_entry_line(text) is not None


def parse_flattened_toc_paragraph(
    text: str,
) -> tuple[str | None, list[InlineTocEntry]] | None:
    """Parse a flattened printed-TOC paragraph containing two or more leader/page entries.

    Example input:
        ``"Contenido Prólogo ....... 3 Capítulo 1 ....... 8 Capítulo 2 ....... 26"``

    Returns:
        ``(optional_heading, entries)`` when at least 2 valid entries are found and no
        long narrative tail follows the last entry; otherwise ``None``.
    """
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return None

    matches = list(_FLATTENED_LEADER_RE.finditer(cleaned))
    if len(matches) < 2:
        return None

    # Ensure there is no narrative prose trailing after the final TOC page number.
    trailing = cleaned[matches[-1].end() :].strip()
    if trailing:
        return None

    heading: str | None = None
    entries: list[InlineTocEntry] = []
    cursor = 0

    for idx, match in enumerate(matches):
        page = match.group("page").strip()
        if not _is_valid_page_token(page):
            return None
        raw_label = cleaned[cursor : match.start()].strip()
        cursor = match.end()

        if idx == 0:
            head_match = _LEADING_TOC_HEADING_RE.match(raw_label)
            if head_match is not None:
                heading = head_match.group("heading").strip()
                raw_label = head_match.group("rest").strip()

        if not _is_plausible_toc_label(raw_label):
            return None
        entries.append(InlineTocEntry(label=raw_label, page_label=page))

    if len(entries) < 2:
        return None
    return heading, entries


def _roman_to_int(token: str) -> int | None:
    """Convert a Roman numeral token (1..399) to an integer, or ``None`` if invalid."""
    low = token.strip().lower()
    if not low or not _ROMAN_RE.match(low):
        return None
    values = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    total = 0
    prev = 0
    for ch in reversed(low):
        val = values[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    return total if total > 0 else None


def _normalize_title(text: str) -> str:
    """Normalize a chapter title for resilient cross-punctuation/accent comparison."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    lowered = ascii_only.lower()
    collapsed = _NON_ALNUM_RE.sub(" ", lowered).strip()
    return collapsed


def _extract_structural_key(text: str) -> tuple[str, int | None] | None:
    """Extract a canonical ``(section_kind, number)`` key from a chapter title if recognized."""
    norm = _normalize_title(text)
    if not norm:
        return None
    tokens = norm.split()
    kind = _SECTION_KIND_ALIASES.get(tokens[0])
    if kind is None:
        return None

    number: int | None = None
    if len(tokens) >= 2:
        second = tokens[1]
        number = int(second) if second.isdigit() else _roman_to_int(second)

    if kind in _NUMBERED_KINDS and number is None:
        return None
    return (kind, number)


def match_toc_entry_to_chapter(
    label: str,
    targets: Sequence[ChapterTarget],
) -> ChapterTarget | None:
    """Match a cleaned inline-TOC entry label to a unique, high-confidence chapter target."""
    if not targets:
        return None
    norm_label = _normalize_title(label)
    if not norm_label:
        return None

    normalized_targets = [(target, _normalize_title(target.title)) for target in targets]

    # 1. Exact normalized title match
    exact = [t for t, nt in normalized_targets if nt == norm_label]
    if len(exact) == 1:
        return exact[0]

    # 2. Token-boundary prefix match (e.g. "capitulo 1" <-> "capitulo 1 el comienzo")
    prefix_matches = [
        t
        for t, nt in normalized_targets
        if nt and (nt.startswith(f"{norm_label} ") or norm_label.startswith(f"{nt} "))
    ]
    if len(prefix_matches) == 1:
        return prefix_matches[0]

    # 3. Structural section/number key match (e.g. "Capítulo I" <-> "Capítulo 1 — Inicio")
    entry_key = _extract_structural_key(label)
    if entry_key is not None:
        key_matches = [
            t for t, _ in normalized_targets if _extract_structural_key(t.title) == entry_key
        ]
        if len(key_matches) == 1:
            return key_matches[0]

    # 4. High-confidence fuzzy similarity with unambiguous margin
    if len(norm_label) >= 4:
        scored = sorted(
            (
                (SequenceMatcher(None, norm_label, nt).ratio(), target)
                for target, nt in normalized_targets
                if nt
            ),
            key=lambda pair: pair[0],
            reverse=True,
        )
        if scored:
            best_score, best_target = scored[0]
            runner_up = scored[1][0] if len(scored) > 1 else 0.0
            if best_score >= 0.85 and (best_score - runner_up) >= 0.10:
                return best_target

    return None


def link_toc_entries(
    entries: Sequence[InlineTocEntry],
    targets: Sequence[ChapterTarget],
) -> tuple[list[InlineTocEntry], int]:
    """Attach reliable target ``href`` links to inline TOC entries.

    Returns:
        ``(linked_entries, linked_count)``.
    """
    linked: list[InlineTocEntry] = []
    linked_count = 0
    for entry in entries:
        target = match_toc_entry_to_chapter(entry.label, targets)
        if target is not None:
            href = f"{target.href}#{target.anchor_id}" if target.anchor_id else target.href
            linked.append(InlineTocEntry(label=entry.label, page_label=entry.page_label, href=href))
            linked_count += 1
        else:
            linked.append(InlineTocEntry(label=entry.label, page_label=entry.page_label, href=None))
    return linked, linked_count


def render_inline_toc_html(
    entries: Sequence[InlineTocEntry],
    *,
    heading: str | None = None,
) -> str:
    """Render a clean semantic XHTML ``<ol class="inline-toc">`` block."""
    parts: list[str] = []
    if heading and heading.strip():
        parts.append(f"  <h2>{escape(heading.strip())}</h2>")
    parts.append('  <ol class="inline-toc">')
    for entry in entries:
        label_esc = escape(entry.label)
        if entry.href:
            parts.append(f'    <li><a href="{escape(entry.href)}">{label_esc}</a></li>')
        else:
            parts.append(f"    <li>{label_esc}</li>")
    parts.append("  </ol>")
    return "\n".join(parts)


def _element_plain_text(elem: etree._Element) -> str:
    """Extract normalized plain text from an XHTML element."""
    raw = "".join(str(chunk) for chunk in elem.itertext())
    return re.sub(r"\s+", " ", raw).strip()


def _element_has_media(elem: etree._Element) -> bool:
    """Return ``True`` if ``elem`` contains ``<img>`` or ``<svg>`` descendants."""
    return any(local_name(desc.tag) in {"img", "svg"} for desc in elem.iter())


def _element_has_links_or_media(elem: etree._Element) -> bool:
    """Return ``True`` if ``elem`` contains ``<a>``, ``<img>``, or ``<svg>`` descendants."""
    return any(local_name(desc.tag) in {"a", "img", "svg"} for desc in elem.iter())


def _extract_single_internal_href(elem: etree._Element) -> str | None:
    """Return the internal ``href`` if ``elem`` contains exactly one internal ``<a>`` link."""
    hrefs: list[str] = []
    for desc in elem.iter():
        if local_name(desc.tag) == "a":
            href = (desc.get("href") or "").strip()
            if href:
                hrefs.append(href)
    if len(hrefs) != 1 or is_external_href(hrefs[0]):
        return None
    return hrefs[0]


def _parse_toc_p_element(
    elem: etree._Element,
    *,
    doc_path: str,
    archive_files: set[str] | None = None,
) -> InlineTocEntry | None:
    """Parse a ``<p>`` TOC entry, supporting both plain text and existing single-``<a>`` links."""
    if _element_has_media(elem):
        return None
    text = _element_plain_text(elem)
    parsed = parse_toc_entry_line(text)
    if parsed is None:
        return None

    raw_href = _extract_single_internal_href(elem)
    if raw_href is None:
        if _element_has_links_or_media(elem):
            # Multiple/external links inside one <p>: skip to avoid altering complex markup.
            return None
        return parsed

    target_path, frag = resolve_epub_path(doc_path, raw_href)
    if archive_files is not None and target_path not in archive_files:
        return parsed
    canonical = f"{target_path}#{frag}" if frag else target_path
    return InlineTocEntry(label=parsed.label, page_label=parsed.page_label, href=canonical)


def _extract_chapter_heading(xhtml_bytes: bytes) -> tuple[str | None, str | None]:
    """Extract the primary heading ``(title, anchor_id)`` from an XHTML document."""
    root = parse_xml_lenient(xhtml_bytes)
    if root is None:
        return None, None
    title_fallback: str | None = None
    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag in {"h1", "h2"}:
            text = _element_plain_text(elem)
            if text:
                return text, elem.get("id")
        elif tag == "title" and title_fallback is None:
            text = _element_plain_text(elem)
            if text:
                title_fallback = text
    return title_fallback, None


def _collect_epub_chapter_targets(
    archive: EpubArchive,
    opf_path: str | None,
) -> tuple[list[str], set[str], list[ChapterTarget]]:
    """Collect spine XHTML paths, NAV paths, and chapter targets for inline TOC linking.

    Preserves all ``toc.ncx`` ``navPoint`` entries in reading order (including multiple
    anchored chapters inside a single Calibre-split HTML file) rather than collapsing to
    one chapter per file.
    """
    nav_paths: set[str] = set()
    ncx_targets: list[ChapterTarget] = []
    spine_xhtmls: list[str] = []

    opf_data = None
    if opf_path and opf_path in archive.files:
        try:
            opf_data = parse_opf(opf_path, archive.files[opf_path])
        except etree.XMLSyntaxError:
            opf_data = None

    if opf_data is not None:
        ncx_path: str | None = None
        for item in opf_data.manifest:
            if item.full_path not in archive.files:
                continue
            if "nav" in (item.properties or "").split():
                nav_paths.add(item.full_path)
            if item.media_type == "application/x-dtbncx+xml" or item.id == opf_data.toc_id:
                ncx_path = item.full_path

        if ncx_path and ncx_path in archive.files:
            ncx_root = parse_xml_lenient(archive.files[ncx_path])
            if ncx_root is not None:
                seen_ncx_dests: set[tuple[str, str | None]] = set()
                for nav_point in ncx_root.iter():
                    if local_name(nav_point.tag) != "navPoint":
                        continue
                    label_text: str | None = None
                    content_src: str | None = None
                    for child in nav_point:
                        ctag = local_name(child.tag)
                        if ctag == "navLabel":
                            label_text = _element_plain_text(child)
                        elif ctag == "content":
                            content_src = child.get("src")
                    if label_text and content_src:
                        target_path, frag = resolve_epub_path(ncx_path, content_src)
                        dest_key = (target_path, frag)
                        if target_path in archive.files and dest_key not in seen_ncx_dests:
                            seen_ncx_dests.add(dest_key)
                            ncx_targets.append(
                                ChapterTarget(
                                    title=clean_toc_label(label_text),
                                    href=target_path,
                                    anchor_id=frag,
                                )
                            )

        for idref in opf_data.spine_idrefs:
            spine_item = opf_data.manifest_by_id.get(idref)
            if spine_item is None or spine_item.full_path not in archive.files:
                continue
            if is_xhtml_media_type(spine_item.media_type, spine_item.full_path):
                spine_xhtmls.append(spine_item.full_path)
    else:
        for member in sorted(archive.files):
            if member.lower().endswith((".xhtml", ".html", ".htm")):
                spine_xhtmls.append(member)

    if ncx_targets:
        targets = [t for t in ncx_targets if t.href not in nav_paths]
        if targets:
            return spine_xhtmls, nav_paths, targets

    targets = []
    for xhtml_path in spine_xhtmls:
        if xhtml_path in nav_paths:
            continue
        heading, anchor_id = _extract_chapter_heading(archive.files[xhtml_path])
        if heading:
            targets.append(ChapterTarget(title=heading, href=xhtml_path, anchor_id=anchor_id))

    return spine_xhtmls, nav_paths, targets


def _build_inline_toc_elements(
    ns_prefix: str,
    entries: Sequence[InlineTocEntry],
    *,
    heading: str | None,
    preserved_ids: Sequence[str],
) -> list[etree._Element]:
    """Build replacement ``<h2>`` (optional) and ``<ol class="inline-toc">`` XML elements."""
    created: list[etree._Element] = []
    remaining_ids = list(preserved_ids)

    if heading and heading.strip():
        h2 = etree.Element(f"{ns_prefix}h2")
        h2.text = heading.strip()
        if remaining_ids:
            h2.set("id", remaining_ids.pop(0))
        created.append(h2)

    ol = etree.Element(f"{ns_prefix}ol")
    ol.set("class", "inline-toc")
    if remaining_ids:
        ol.set("id", remaining_ids.pop(0))

    for entry in entries:
        li = etree.SubElement(ol, f"{ns_prefix}li")
        if remaining_ids:
            li.set("id", remaining_ids.pop(0))
        if entry.href:
            link = etree.SubElement(li, f"{ns_prefix}a")
            link.set("href", entry.href)
            link.text = entry.label
        else:
            li.text = entry.label

    # Preserve any extra anchor IDs safely on empty spans inside the last <li> if needed.
    if remaining_ids and len(ol) > 0:
        last_li = ol[-1]
        for extra_id in remaining_ids:
            span = etree.SubElement(last_li, f"{ns_prefix}span")
            span.set("id", extra_id)

    created.append(ol)
    return created


def _rebase_existing_href(
    dest_doc_path: str,
    canonical_href: str,
) -> str:
    """Convert a canonical archive path (with optional ``#fragment``) to a relative href."""
    if "#" in canonical_href:
        target_path, frag = canonical_href.split("#", 1)
        return make_relative_href(dest_doc_path, target_path, frag or None)
    return make_relative_href(dest_doc_path, canonical_href, None)


def _rebuild_toc_in_container(
    container: etree._Element,
    *,
    doc_path: str,
    targets: Sequence[ChapterTarget],
    ns_prefix: str,
    archive_files: set[str] | None = None,
) -> tuple[int, int]:
    """Scan direct children of ``container`` and rebuild broken printed-TOC paragraphs."""
    # Exclude self-links pointing back to the TOC document itself (for unlinked matching).
    eligible_targets = [t for t in targets if t.href != doc_path]
    blocks_rebuilt = 0
    entries_linked = 0

    idx = 0
    while idx < len(container):
        elem = container[idx]
        tag = local_name(elem.tag)

        # Recurse into simple wrapper blocks (e.g. <div>, <section>)
        if tag in {"div", "section"}:
            sub_blocks, sub_linked = _rebuild_toc_in_container(
                elem,
                doc_path=doc_path,
                targets=targets,
                ns_prefix=ns_prefix,
                archive_files=archive_files,
            )
            blocks_rebuilt += sub_blocks
            entries_linked += sub_linked
            idx += 1
            continue

        if tag not in {"p", "h1", "h2", "h3"} or _element_has_media(elem):
            idx += 1
            continue

        text = _element_plain_text(elem)

        # Case A: Single flattened plain-text paragraph containing >= 2 TOC entries
        if tag == "p" and not _element_has_links_or_media(elem):
            flattened = parse_flattened_toc_paragraph(text)
            if flattened is not None:
                heading, raw_entries = flattened
                resolved_entries: list[InlineTocEntry] = []
                for entry in raw_entries:
                    matched = match_toc_entry_to_chapter(entry.label, eligible_targets)
                    if matched is not None:
                        rel_href = make_relative_href(doc_path, matched.href, matched.anchor_id)
                        resolved_entries.append(
                            InlineTocEntry(
                                label=entry.label, page_label=entry.page_label, href=rel_href
                            )
                        )
                        entries_linked += 1
                    else:
                        resolved_entries.append(entry)

                preserved_ids = [elem_id for elem_id in (elem.get("id"),) if elem_id]
                replacements = _build_inline_toc_elements(
                    ns_prefix,
                    resolved_entries,
                    heading=heading,
                    preserved_ids=preserved_ids,
                )
                container.remove(elem)
                for offset, new_el in enumerate(replacements):
                    container.insert(idx + offset, new_el)
                blocks_rebuilt += 1
                idx += len(replacements)
                continue

        # Case B: Run of >= 2 consecutive <p> TOC entries (plain or linked), optional heading above
        start_idx = idx
        heading_text: str | None = None
        probe_idx = idx
        if not _element_has_links_or_media(elem) and is_inline_toc_heading(text):
            heading_text = text.rstrip(":").strip()
            probe_idx = idx + 1
        elif tag != "p":
            idx += 1
            continue

        run_entries: list[InlineTocEntry] = []
        run_elements: list[etree._Element] = []
        while probe_idx < len(container):
            cand = container[probe_idx]
            if local_name(cand.tag) != "p":
                break
            parsed = _parse_toc_p_element(cand, doc_path=doc_path, archive_files=archive_files)
            if parsed is None:
                break
            run_entries.append(parsed)
            run_elements.append(cand)
            probe_idx += 1

        if len(run_entries) >= 2:
            to_replace = ([elem] if heading_text is not None else []) + run_elements
            preserved_ids = [
                el_id for el in to_replace if (el_id := el.get("id")) is not None and el_id
            ]
            resolved_entries = []
            for entry in run_entries:
                if entry.href is not None:
                    rel_href = _rebase_existing_href(doc_path, entry.href)
                    resolved_entries.append(
                        InlineTocEntry(
                            label=entry.label, page_label=entry.page_label, href=rel_href
                        )
                    )
                    entries_linked += 1
                else:
                    matched = match_toc_entry_to_chapter(entry.label, eligible_targets)
                    if matched is not None:
                        rel_href = make_relative_href(doc_path, matched.href, matched.anchor_id)
                        resolved_entries.append(
                            InlineTocEntry(
                                label=entry.label, page_label=entry.page_label, href=rel_href
                            )
                        )
                        entries_linked += 1
                    else:
                        resolved_entries.append(entry)

            replacements = _build_inline_toc_elements(
                ns_prefix,
                resolved_entries,
                heading=heading_text,
                preserved_ids=preserved_ids,
            )
            for old_el in to_replace:
                container.remove(old_el)
            for offset, new_el in enumerate(replacements):
                container.insert(start_idx + offset, new_el)
            blocks_rebuilt += 1
            idx = start_idx + len(replacements)
            continue

        idx += 1

    return blocks_rebuilt, entries_linked


def rebuild_inline_toc_in_epub(
    archive: EpubArchive,
    opf_path: str | None,
) -> tuple[int, int, list[str]]:
    """Rebuild printed inline-TOC paragraphs in an EPUB archive into linked XHTML lists.

    Skips EPUB 3 ``nav.xhtml`` documents and preserves any ``id`` attributes on replaced
    elements.

    Returns:
        ``(blocks_rebuilt, entries_linked, modified_files)``.
    """
    spine_xhtmls, nav_paths, targets = _collect_epub_chapter_targets(archive, opf_path)
    total_blocks = 0
    total_linked = 0
    modified_files: list[str] = []

    for xhtml_path in spine_xhtmls:
        if xhtml_path in nav_paths or xhtml_path not in archive.files:
            continue
        root = parse_xml_lenient(archive.files[xhtml_path])
        if root is None:
            continue

        body: etree._Element | None = None
        for elem in root.iter():
            if local_name(elem.tag) == "body":
                body = elem
                break
        if body is None:
            continue

        ns_prefix = (
            f"{{{XHTML_NS}}}"
            if isinstance(root.tag, str) and root.tag.startswith(f"{{{XHTML_NS}}}")
            else ""
        )

        blocks, linked = _rebuild_toc_in_container(
            body,
            doc_path=xhtml_path,
            targets=targets,
            ns_prefix=ns_prefix,
            archive_files=set(archive.files.keys()),
        )
        if blocks > 0:
            archive.files[xhtml_path] = serialize_xml_utf8(root)
            total_blocks += blocks
            total_linked += linked
            modified_files.append(xhtml_path)

    return total_blocks, total_linked, modified_files


def default_toc_title_for_language(language: str | None) -> str:
    """Return a natural editorial TOC heading for a BCP 47 language code."""
    primary = (language or "en").strip().split("-", 1)[0].split("_", 1)[0].lower()
    return _TOC_TITLE_BY_LANG.get(primary, "Contents")


def resolve_toc_title(
    explicit_title: str | None,
    detected_heading: str | None,
    language: str | None,
) -> tuple[str, bool]:
    """Resolve the TOC page heading with clear priority: explicit -> detected -> language default.

    Returns:
        ``(resolved_title, fallback_used)`` where ``fallback_used`` is ``True`` only when
        neither an explicit override nor a detected printed heading was available.
    """
    if explicit_title and explicit_title.strip():
        return explicit_title.strip(), False
    if detected_heading and detected_heading.strip():
        return detected_heading.strip(), False
    return default_toc_title_for_language(language), True


def render_title_page_xhtml(
    title: str,
    *,
    author: str | None = None,
    subtitle: str | None = None,
    series: str | None = None,
    series_index: str | None = None,
    language: str = "en",
    css_href: str | None = "styles.css",
    is_bold: bool | None = None,
    is_italic: bool = False,
    is_tracked: bool = False,
    epub3: bool = True,
) -> bytes:
    """Render a centered, standalone EPUB title page (``titlepage.xhtml``)."""
    lang_esc = escape(language or "en")
    title_classes = ["book-title"]
    if is_italic:
        title_classes.append("title-italic")
    if is_bold is False:
        title_classes.append("title-regular")
    if is_tracked:
        title_classes.append("tracked")
    class_attr = " ".join(title_classes)

    inner_lines = [f'    <h1 class="{class_attr}">{escape(title)}</h1>']
    if subtitle and subtitle.strip():
        inner_lines.append(f'    <p class="book-subtitle">{escape(subtitle.strip())}</p>')
    clean_author = (author or "").strip()
    if clean_author and clean_author.lower() not in {"unknown", "unknown author"}:
        inner_lines.append(f'    <p class="book-author">{escape(clean_author)}</p>')
    if series and series.strip():
        series_label = series.strip()
        if series_index and series_index.strip():
            series_label = f"{series_label} #{series_index.strip()}"
        inner_lines.append(f'    <p class="book-series">{escape(series_label)}</p>')

    head_style = (
        f'  <link rel="stylesheet" type="text/css" href="{escape(css_href)}"/>\n'
        if css_href
        else f'  <style type="text/css">\n{FRONTMATTER_CSS}  </style>\n'
    )
    doctype = (
        "<!DOCTYPE html>\n"
        if epub3
        else (
            '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
            '"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n'
        )
    )
    wrapper_tag = "section" if epub3 else "div"
    inner_html = "\n".join(inner_lines)
    doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f"{doctype}"
        f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang_esc}">\n'
        "<head>\n"
        f"  <title>{escape(title)}</title>\n"
        f"{head_style}"
        "</head>\n"
        "<body>\n"
        f'  <{wrapper_tag} class="title-page">\n'
        f"{inner_html}\n"
        f"  </{wrapper_tag}>\n"
        "</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def render_standalone_toc_xhtml(
    toc_title: str,
    entries: Sequence[InlineTocEntry],
    *,
    language: str = "en",
    css_href: str | None = "styles.css",
    epub3: bool = True,
) -> bytes:
    """Render a dedicated standalone HTML Table of Contents page (``contents.xhtml``)."""
    lang_esc = escape(language or "en")
    head_style = (
        f'  <link rel="stylesheet" type="text/css" href="{escape(css_href)}"/>\n'
        if css_href
        else f'  <style type="text/css">\n{FRONTMATTER_CSS}  </style>\n'
    )
    doctype = (
        "<!DOCTYPE html>\n"
        if epub3
        else (
            '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
            '"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n'
        )
    )
    list_html = render_inline_toc_html(entries, heading=None)
    doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f"{doctype}"
        f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang_esc}">\n'
        "<head>\n"
        f"  <title>{escape(toc_title)}</title>\n"
        f"{head_style}"
        "</head>\n"
        "<body>\n"
        f'  <h1 id="contents-heading">{escape(toc_title)}</h1>\n'
        f"{list_html}\n"
        "</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def _unique_opf_item_path_and_id(
    archive: EpubArchive,
    opf_dir: str,
    existing_ids: set[str],
    base_name: str,
    base_id: str,
) -> tuple[str, str, str]:
    """Allocate a collision-safe ``(full_path, rel_href, item_id)`` inside ``opf_dir``."""
    stem, ext = posixpath.splitext(base_name)
    idx = 0
    while True:
        cand_name = base_name if idx == 0 else f"{stem}_{idx}{ext}"
        full_path = posixpath.join(opf_dir, cand_name) if opf_dir else cand_name
        if full_path not in archive.files:
            break
        idx += 1

    item_id = base_id
    id_idx = 1
    while item_id in existing_ids:
        item_id = f"{base_id}_{id_idx}"
        id_idx += 1
    return full_path, cand_name, item_id


def _insert_opf_spine_xhtml(
    archive: EpubArchive,
    opf_path: str,
    *,
    full_path: str,
    rel_href: str,
    item_id: str,
    xhtml_bytes: bytes,
    after_ids: set[str],
) -> None:
    """Store an XHTML document in ``archive`` and insert it into OPF manifest & spine."""
    root = parse_xml_lenient(archive.files[opf_path])
    if root is None:
        return

    opf_ns = (
        root.tag.split("}", 1)[0][1:]
        if isinstance(root.tag, str) and root.tag.startswith("{")
        else OPF_NS
    )
    ns_prefix = f"{{{opf_ns}}}"

    manifest_el: etree._Element | None = None
    spine_el: etree._Element | None = None
    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag == "manifest" and manifest_el is None:
            manifest_el = elem
        elif tag == "spine" and spine_el is None:
            spine_el = elem

    if manifest_el is None or spine_el is None:
        return

    item_el = etree.SubElement(manifest_el, f"{ns_prefix}item")
    item_el.set("id", item_id)
    item_el.set("href", rel_href)
    item_el.set("media-type", "application/xhtml+xml")

    insert_pos = 0
    for pos, child in enumerate(list(spine_el)):
        if local_name(child.tag) == "itemref":
            idref = (child.get("idref") or "").strip()
            if idref in after_ids:
                insert_pos = pos + 1
            else:
                break

    itemref_el = etree.Element(f"{ns_prefix}itemref")
    itemref_el.set("idref", item_id)
    spine_el.insert(insert_pos, itemref_el)

    archive.files[full_path] = xhtml_bytes
    archive.files[opf_path] = serialize_xml_utf8(root)


def _extract_first_printed_toc_from_container(
    container: etree._Element,
    *,
    doc_path: str,
    archive_files: set[str] | None = None,
) -> tuple[str | None, list[InlineTocEntry]] | None:
    """Extract and remove the first printed-TOC paragraph block, migrating any ``id`` anchors.

    Supports both plain-text TOC entries and existing single-``<a>`` linked TOC entries with
    dot/dash leaders and printed page numbers (e.g. Calibre/Word PDF-to-EPUB exports).
    """
    idx = 0
    while idx < len(container):
        elem = container[idx]
        tag = local_name(elem.tag)
        if tag in {"div", "section"}:
            found = _extract_first_printed_toc_from_container(
                elem, doc_path=doc_path, archive_files=archive_files
            )
            if found is not None:
                return found
            idx += 1
            continue

        if tag not in {"p", "h1", "h2", "h3"} or _element_has_media(elem):
            idx += 1
            continue

        text = _element_plain_text(elem)
        ns_prefix = (
            f"{{{XHTML_NS}}}"
            if isinstance(elem.tag, str) and elem.tag.startswith(f"{{{XHTML_NS}}}")
            else ""
        )

        # Case A: flattened plain-text paragraph
        if tag == "p" and not _element_has_links_or_media(elem):
            flattened = parse_flattened_toc_paragraph(text)
            if flattened is not None:
                heading, entries = flattened
                preserved = [elem_id for elem_id in (elem.get("id"),) if elem_id]
                container.remove(elem)
                _migrate_removed_ids(container, idx, preserved, ns_prefix)
                return heading, entries

        # Case B: consecutive <p> entries (plain or linked), optionally preceded by heading
        heading_text: str | None = None
        probe_idx = idx
        if not _element_has_links_or_media(elem) and is_inline_toc_heading(text):
            heading_text = text.rstrip(":").strip()
            probe_idx = idx + 1
        elif tag != "p":
            idx += 1
            continue

        run_entries: list[InlineTocEntry] = []
        run_elements: list[etree._Element] = []
        while probe_idx < len(container):
            cand = container[probe_idx]
            if local_name(cand.tag) != "p":
                break
            parsed = _parse_toc_p_element(cand, doc_path=doc_path, archive_files=archive_files)
            if parsed is None:
                break
            run_entries.append(parsed)
            run_elements.append(cand)
            probe_idx += 1

        if len(run_entries) >= 2:
            to_remove = ([elem] if heading_text is not None else []) + run_elements
            preserved = [el_id for el in to_remove if (el_id := el.get("id")) is not None and el_id]
            for old_el in to_remove:
                container.remove(old_el)
            _migrate_removed_ids(container, idx, preserved, ns_prefix)
            return heading_text, run_entries

        idx += 1
    return None


def _migrate_removed_ids(
    container: etree._Element,
    at_idx: int,
    preserved_ids: Sequence[str],
    ns_prefix: str,
) -> None:
    """Preserve anchor ``id`` attributes after removing printed-TOC elements."""
    remaining = list(preserved_ids)
    if not remaining:
        return
    if at_idx < len(container) and not container[at_idx].get("id"):
        container[at_idx].set("id", remaining.pop(0))
    for offset, extra_id in enumerate(remaining):
        anchor = etree.Element(f"{ns_prefix}div")
        anchor.set("id", extra_id)
        container.insert(at_idx + offset, anchor)


def ensure_epub_title_page(archive: EpubArchive, opf_path: str | None) -> tuple[bool, str | None]:
    """Ensure an existing EPUB has a centered standalone ``titlepage.xhtml`` after cover.

    Returns:
        ``(created, created_path)``; returns ``(False, None)`` if a title page already exists.
    """
    if not opf_path or opf_path not in archive.files:
        return False, None
    try:
        opf_data = parse_opf(opf_path, archive.files[opf_path])
    except etree.XMLSyntaxError:
        return False, None

    cover_like_ids: set[str] = set()
    for idref in opf_data.spine_idrefs:
        item = opf_data.manifest_by_id.get(idref)
        if item is None:
            continue
        low_path = item.full_path.lower()
        low_id = idref.lower()
        if "cover" in low_path or "cover" in low_id:
            cover_like_ids.add(idref)
            continue
        if "titlepage" in low_path or "title_page" in low_path or "titlepage" in low_id:
            return False, None
        payload = archive.files.get(item.full_path, b"")
        if b'class="title-page"' in payload:
            return False, None

    title = (opf_data.title or "Untitled Book").strip()
    author = opf_data.author
    language = opf_data.language or "en"
    epub3 = opf_data.version.startswith("3")

    full_path, rel_href, item_id = _unique_opf_item_path_and_id(
        archive,
        opf_data.opf_dir,
        set(opf_data.manifest_by_id.keys()),
        "titlepage.xhtml",
        "titlepage",
    )
    xhtml_bytes = render_title_page_xhtml(
        title,
        author=author,
        language=language,
        css_href=None,
        epub3=epub3,
    )
    _insert_opf_spine_xhtml(
        archive,
        opf_path,
        full_path=full_path,
        rel_href=rel_href,
        item_id=item_id,
        xhtml_bytes=xhtml_bytes,
        after_ids=cover_like_ids,
    )
    return True, full_path


def _parse_existing_standalone_toc(
    doc_path: str,
    xhtml_bytes: bytes,
    archive_files: set[str],
) -> tuple[str | None, list[InlineTocEntry], str | None]:
    """Parse heading, entries (with canonical archive hrefs), and stylesheet from a TOC page."""
    root = parse_xml_lenient(xhtml_bytes)
    if root is None:
        return None, [], None

    heading: str | None = None
    css_href: str | None = None
    entries: list[InlineTocEntry] = []

    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag == "link" and css_href is None:
            rel = (elem.get("rel") or "").lower()
            href = (elem.get("href") or "").strip()
            if "stylesheet" in rel and href:
                css_href = href
        elif tag in {"h1", "h2"} and heading is None:
            txt = _element_plain_text(elem)
            if txt:
                heading = txt
        elif tag == "li":
            txt = _element_plain_text(elem)
            if not txt:
                continue
            raw_href = _extract_single_internal_href(elem)
            canonical_href: str | None = None
            if raw_href is not None:
                target_path, frag = resolve_epub_path(doc_path, raw_href)
                if target_path in archive_files:
                    canonical_href = f"{target_path}#{frag}" if frag else target_path
            entries.append(InlineTocEntry(label=txt, href=canonical_href))

    return heading, entries, css_href


def _deduplicate_toc_entries(entries: Sequence[InlineTocEntry]) -> list[InlineTocEntry]:
    """Deduplicate TOC entries by normalized label while preferring linked entries."""
    result: list[InlineTocEntry] = []
    index_by_key: dict[str, int] = {}
    for entry in entries:
        key = _normalize_title(entry.label) or entry.label.strip().casefold()
        existing_idx = index_by_key.get(key)
        if existing_idx is None:
            index_by_key[key] = len(result)
            result.append(entry)
        elif result[existing_idx].href is None and entry.href is not None:
            result[existing_idx] = entry
    return result


def apply_toc_page_mode_to_epub(
    archive: EpubArchive,
    opf_path: str | None,
    *,
    mode: TocPageMode,
    toc_title: str | None = None,
) -> tuple[int, int, str | None, bool, list[str]]:
    """Apply ``TocPageMode`` (``standalone`` | ``inline`` | ``none``) to an existing EPUB.

    Returns:
        ``(blocks_rebuilt, entries_linked, toc_title_used, fallback_used, modified_files)``.
    """
    if mode is TocPageMode.NONE:
        return 0, 0, None, False, []

    if mode is TocPageMode.INLINE:
        blocks, linked, modified = rebuild_inline_toc_in_epub(archive, opf_path)
        return blocks, linked, None, False, modified

    # Standalone mode: extract existing broken printed TOC if present, or generate from chapters.
    if not opf_path or opf_path not in archive.files:
        return 0, 0, None, False, []
    try:
        opf_data = parse_opf(opf_path, archive.files[opf_path])
    except etree.XMLSyntaxError:
        return 0, 0, None, False, []

    spine_xhtmls, nav_paths, all_targets = _collect_epub_chapter_targets(archive, opf_path)
    front_ids: set[str] = set()
    front_paths: set[str] = set()
    existing_standalone_toc_paths: list[str] = []
    for idref in opf_data.spine_idrefs:
        item = opf_data.manifest_by_id.get(idref)
        if item is None:
            continue
        low_path = item.full_path.lower()
        low_id = idref.lower()
        if any(tok in low_path or tok in low_id for tok in ("cover", "titlepage", "title_page")):
            front_ids.add(idref)
            front_paths.add(item.full_path)
            continue
        if item.full_path not in nav_paths:
            payload = archive.files.get(item.full_path, b"")
            is_existing_toc = (
                b'class="toc-page"' in payload
                or b'class="toc-list"' in payload
                or (
                    posixpath.basename(low_path) in {"contents.xhtml", "toc.xhtml"}
                    and b"<ol" in payload
                    and b"<a " in payload
                )
            )
            if is_existing_toc:
                existing_standalone_toc_paths.append(item.full_path)
                front_paths.add(item.full_path)

    # Search for all printed broken TOC blocks (including multi-page continuations)
    extracted_heading: str | None = None
    extracted_entries: list[InlineTocEntry] = []
    modified_files: list[str] = []
    archive_file_set = set(archive.files.keys())

    for xhtml_path in spine_xhtmls:
        if xhtml_path in nav_paths or xhtml_path in front_paths or xhtml_path not in archive.files:
            continue
        root = parse_xml_lenient(archive.files[xhtml_path])
        if root is None:
            continue
        body: etree._Element | None = None
        for elem in root.iter():
            if local_name(elem.tag) == "body":
                body = elem
                break
        if body is None:
            continue

        file_changed = False
        while True:
            found = _extract_first_printed_toc_from_container(
                body, doc_path=xhtml_path, archive_files=archive_file_set
            )
            if found is None:
                break
            block_heading, block_entries = found
            if extracted_heading is None and block_heading:
                extracted_heading = block_heading
            extracted_entries.extend(block_entries)
            file_changed = True

        if file_changed:
            archive.files[xhtml_path] = serialize_xml_utf8(root)
            modified_files.append(xhtml_path)

    # Idempotency: if a clean standalone TOC page already exists and no new broken printed TOC
    # block was extracted, do not create a duplicate contents_1.xhtml page.
    if not extracted_entries and existing_standalone_toc_paths:
        return 0, 0, None, False, []

    updating_existing = bool(existing_standalone_toc_paths)
    existing_css_href: str | None = None
    combined_input_entries: list[InlineTocEntry] = []

    if updating_existing:
        full_path = existing_standalone_toc_paths[0]
        rel_href = ""
        item_id = ""
        ex_heading, ex_entries, existing_css_href = _parse_existing_standalone_toc(
            full_path, archive.files[full_path], archive_file_set
        )
        if extracted_heading is None and ex_heading:
            extracted_heading = ex_heading
        combined_input_entries = _deduplicate_toc_entries([*ex_entries, *extracted_entries])
    else:
        full_path, rel_href, item_id = _unique_opf_item_path_and_id(
            archive,
            opf_data.opf_dir,
            set(opf_data.manifest_by_id.keys()),
            "contents.xhtml",
            "contents",
        )
        combined_input_entries = _deduplicate_toc_entries(extracted_entries)

    eligible_targets = [t for t in all_targets if t.href not in front_paths and t.href != full_path]
    resolved_entries: list[InlineTocEntry] = []
    entries_linked = 0

    if combined_input_entries:
        for entry in combined_input_entries:
            if entry.href is not None:
                href = _rebase_existing_href(full_path, entry.href)
                resolved_entries.append(
                    InlineTocEntry(label=entry.label, page_label=entry.page_label, href=href)
                )
                entries_linked += 1
            else:
                matched = match_toc_entry_to_chapter(entry.label, eligible_targets)
                if matched is not None:
                    href = make_relative_href(full_path, matched.href, matched.anchor_id)
                    resolved_entries.append(
                        InlineTocEntry(label=entry.label, page_label=entry.page_label, href=href)
                    )
                    entries_linked += 1
                else:
                    resolved_entries.append(entry)

        # Fallback to generated clickable TOC when printed entries yield 0 or <25% links.
        link_ratio = entries_linked / max(1, len(resolved_entries))
        if eligible_targets and (
            entries_linked == 0 or (len(eligible_targets) >= 2 and link_ratio < 0.25)
        ):
            resolved_entries = [
                InlineTocEntry(
                    label=target.title,
                    href=make_relative_href(full_path, target.href, target.anchor_id),
                )
                for target in eligible_targets
            ]
            entries_linked = len(resolved_entries)
    else:
        if not eligible_targets:
            return 0, 0, None, False, []
        for target in eligible_targets:
            href = make_relative_href(full_path, target.href, target.anchor_id)
            resolved_entries.append(InlineTocEntry(label=target.title, href=href))
            entries_linked += 1

    final_title, fallback_used = resolve_toc_title(toc_title, extracted_heading, opf_data.language)
    xhtml_bytes = render_standalone_toc_xhtml(
        final_title,
        resolved_entries,
        language=opf_data.language or "en",
        css_href=existing_css_href,
        epub3=opf_data.version.startswith("3"),
    )
    if updating_existing:
        archive.files[full_path] = xhtml_bytes
    else:
        _insert_opf_spine_xhtml(
            archive,
            opf_path,
            full_path=full_path,
            rel_href=rel_href,
            item_id=item_id,
            xhtml_bytes=xhtml_bytes,
            after_ids=front_ids,
        )
    if full_path not in modified_files:
        modified_files.append(full_path)
    return 1, entries_linked, final_title, fallback_used, modified_files
