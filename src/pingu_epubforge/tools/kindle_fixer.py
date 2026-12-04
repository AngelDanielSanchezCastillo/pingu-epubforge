"""Deterministic structural repairs for Send to Kindle and e-reader compatibility."""

from __future__ import annotations

import posixpath
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from lxml import etree

from pingu_epubforge.core.epub_io import EpubArchive, is_os_junk, resolve_output_path
from pingu_epubforge.core.models import FixAction, FixReport
from pingu_epubforge.core.xml_utils import (
    XLINK_NS,
    ensure_utf8_xml_declaration,
    extract_element_ids,
    extract_opf_path,
    is_external_href,
    is_xhtml_media_type,
    local_name,
    make_relative_href,
    parse_opf,
    parse_xml,
    parse_xml_lenient,
    resolve_epub_path,
)
from pingu_epubforge.tools.auditor import audit_epub

_UNSAFE_ASCII_RE = re.compile(r"[^A-Za-z0-9._-]+")
_CSS_URL_RE = re.compile(r"""url\(\s*(['"]?)([^'")]+)\1\s*\)""", re.IGNORECASE)
_TOC_DOT_LEADER_RE = re.compile(
    r"\s*(?:\.{2,}|(?:\.\s+){2,}\.?|…+|·{2,})\s*(?:[0-9]+|[ivxlcdm]+)?\s*$",
    re.IGNORECASE,
)


def _serialize_xml_utf8(root: etree._Element) -> bytes:
    """Serialize an lxml element with a canonical double-quoted UTF-8 XML declaration."""
    body = etree.tostring(root, encoding="utf-8", xml_declaration=False)
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + body + b"\n"


def _sanitize_segment_ascii(segment: str) -> str:
    """Transliterate a single path segment into a safe ASCII filename."""
    nfkd = unicodedata.normalize("NFKD", segment)
    ascii_only = nfkd.encode("ascii", "ignore").decode("ascii")
    stem, ext = posixpath.splitext(ascii_only)
    clean_stem = _UNSAFE_ASCII_RE.sub("_", stem).strip("._-") or "file"
    clean_ext = _UNSAFE_ASCII_RE.sub("", ext)
    return f"{clean_stem}{clean_ext}"


def _to_safe_ascii_path(member_path: str, taken: set[str]) -> str:
    """Convert a POSIX EPUB member path into a unique, safe ASCII path."""
    parts = [p for p in member_path.split("/") if p]
    if not parts:
        return member_path

    sanitized_dirs = [_sanitize_segment_ascii(part) for part in parts[:-1]]
    sanitized_file = _sanitize_segment_ascii(parts[-1])
    candidate = "/".join([*sanitized_dirs, sanitized_file])

    if candidate not in taken:
        return candidate

    stem, ext = posixpath.splitext(sanitized_file)
    counter = 1
    while True:
        alt = "/".join([*sanitized_dirs, f"{stem}_{counter}{ext}"])
        if alt not in taken:
            return alt
        counter += 1


def _needs_filename_normalization(member_path: str) -> bool:
    """Return ``True`` if a member path contains non-ASCII or decomposed Unicode characters."""
    if not member_path.isascii():
        return True
    return unicodedata.normalize("NFC", member_path) != member_path


def _lookup_rename(
    resolved_path: str,
    rename_map: dict[str, str],
    nfc_rename_map: dict[str, str],
) -> str | None:
    """Find the renamed ASCII path for ``resolved_path`` across exact and NFC forms."""
    if resolved_path in rename_map:
        return rename_map[resolved_path]
    return nfc_rename_map.get(unicodedata.normalize("NFC", resolved_path))


def _rewrite_css_urls(
    css_path: str,
    css_bytes: bytes,
    rename_map: dict[str, str],
    nfc_rename_map: dict[str, str],
) -> tuple[bytes, bool]:
    """Rewrite ``url(...)`` references inside a CSS file after asset renames."""
    try:
        css_text = css_bytes.decode("utf-8")
    except UnicodeDecodeError:
        css_text = css_bytes.decode("latin-1")

    changed = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal changed
        quote_char = match.group(1)
        raw_url = match.group(2).strip()
        if not raw_url or is_external_href(raw_url):
            return match.group(0)
        target_path, fragment = resolve_epub_path(css_path, raw_url)
        new_target = _lookup_rename(target_path, rename_map, nfc_rename_map)
        if new_target is None:
            return match.group(0)
        changed = True
        new_href = make_relative_href(css_path, new_target, fragment)
        return f"url({quote_char}{new_href}{quote_char})"

    updated = _CSS_URL_RE.sub(_replace, css_text)
    if not changed:
        return css_bytes, False
    return updated.encode("utf-8"), True


def _rewrite_xml_references(
    doc_path: str,
    doc_bytes: bytes,
    rename_map: dict[str, str],
    nfc_rename_map: dict[str, str],
    *,
    is_opf: bool = False,
    is_ncx: bool = False,
) -> tuple[bytes, bool]:
    """Update file references inside OPF, NCX, NAV, or XHTML documents after renames."""
    root = parse_xml_lenient(doc_bytes)
    if root is None:
        return doc_bytes, False

    changed = False
    xlink_href_attr = f"{{{XLINK_NS}}}href"

    for elem in root.iter():
        tag = local_name(elem.tag)
        attr_names: tuple[str, ...] = ()
        if is_opf and tag in {"item", "reference"}:
            attr_names = ("href",)
        elif is_ncx and tag == "content":
            attr_names = ("src",)
        elif not is_opf and not is_ncx:
            if tag in {"a", "link", "area"}:
                attr_names = ("href",)
            elif tag in {"img", "script", "audio", "video", "source"}:
                attr_names = ("src",)
            elif tag == "image":
                attr_names = (xlink_href_attr, "href")

        for attr in attr_names:
            raw_val = elem.get(attr)
            if not raw_val or is_external_href(raw_val):
                continue
            target_path, fragment = resolve_epub_path(doc_path, raw_val)
            new_target = _lookup_rename(target_path, rename_map, nfc_rename_map)
            if new_target is None:
                continue
            new_href = make_relative_href(doc_path, new_target, fragment)
            if new_href != raw_val:
                elem.set(attr, new_href)
                changed = True

    if not changed:
        return doc_bytes, False
    return _serialize_xml_utf8(root), True


def _clean_toc_label(text: str) -> str:
    """Strip trailing printed-PDF dot leaders and page numbers from a TOC label."""
    cleaned = _TOC_DOT_LEADER_RE.sub("", text).strip()
    return cleaned if cleaned else text.strip()


def _repair_nav_and_clean_toc(
    doc_path: str,
    doc_bytes: bytes,
    *,
    is_ncx: bool,
    clean_toc: bool,
    files: dict[str, bytes],
    ids_by_file: dict[str, set[str]],
    id_locations: dict[str, list[str]],
    actions: list[FixAction],
) -> bytes:
    """Repair broken NCX/NAV targets via unique anchor lookup and optionally clean labels."""
    root = parse_xml_lenient(doc_bytes)
    if root is None:
        return doc_bytes

    changed = False
    action_kind = "fix_ncx_target" if is_ncx else "fix_nav_target"

    for elem in root.iter():
        tag = local_name(elem.tag)

        # 1. Repair broken target file/anchor if anchor uniquely exists elsewhere
        if (is_ncx and tag == "content") or (not is_ncx and tag == "a"):
            attr = "src" if is_ncx else "href"
            raw_ref = elem.get(attr, "").strip()
            if raw_ref and not is_external_href(raw_ref):
                target_path, fragment = resolve_epub_path(doc_path, raw_ref)
                target_valid = target_path in files and (
                    fragment is None or fragment in ids_by_file.get(target_path, set())
                )
                if not target_valid and fragment:
                    candidates = id_locations.get(fragment, [])
                    if len(candidates) == 1:
                        correct_file = candidates[0]
                        new_ref = make_relative_href(doc_path, correct_file, fragment)
                        if new_ref != raw_ref:
                            elem.set(attr, new_ref)
                            changed = True
                            actions.append(
                                FixAction(
                                    kind=action_kind,
                                    description=(
                                        f"Re-pointed navigation target '{raw_ref}' -> '{new_ref}' "
                                        f"in '{doc_path}'."
                                    ),
                                    source=raw_ref,
                                    target=new_ref,
                                )
                            )

        # 2. Optional dot-leader TOC cleanup
        if clean_toc:
            if is_ncx and tag == "text" and elem.text:
                parent = elem.getparent()
                if parent is not None and local_name(parent.tag) == "navLabel":
                    cleaned = _clean_toc_label(elem.text)
                    if cleaned != elem.text:
                        actions.append(
                            FixAction(
                                kind="clean_toc_label",
                                description=f"Cleaned TOC label '{elem.text}' -> '{cleaned}'.",
                                source=elem.text,
                                target=cleaned,
                            )
                        )
                        elem.text = cleaned
                        changed = True
            elif not is_ncx and tag == "a" and elem.text:
                cleaned = _clean_toc_label(elem.text)
                if cleaned != elem.text:
                    actions.append(
                        FixAction(
                            kind="clean_toc_label",
                            description=f"Cleaned NAV label '{elem.text}' -> '{cleaned}'.",
                            source=elem.text,
                            target=cleaned,
                        )
                    )
                    elem.text = cleaned
                    changed = True

    return _serialize_xml_utf8(root) if changed else doc_bytes


def _repair_internal_links(
    doc_path: str,
    doc_bytes: bytes,
    files: dict[str, bytes],
    ids_by_file: dict[str, set[str]],
    id_locations: dict[str, list[str]],
    actions: list[FixAction],
) -> bytes:
    """Repair misaligned internal anchor/footnote links when the anchor exists uniquely."""
    root = parse_xml_lenient(doc_bytes)
    if root is None:
        return doc_bytes

    changed = False
    for elem in root.iter():
        if local_name(elem.tag) != "a":
            continue
        raw_href = elem.get("href", "").strip()
        if not raw_href or is_external_href(raw_href):
            continue

        target_path, fragment = resolve_epub_path(doc_path, raw_href)
        if not fragment:
            continue

        target_valid = target_path in files and fragment in ids_by_file.get(target_path, set())
        if target_valid:
            continue

        candidates = id_locations.get(fragment, [])
        if len(candidates) == 1:
            correct_file = candidates[0]
            new_href = make_relative_href(doc_path, correct_file, fragment)
            if new_href != raw_href:
                elem.set("href", new_href)
                changed = True
                actions.append(
                    FixAction(
                        kind="fix_internal_link",
                        description=(
                            f"Repaired internal link '{raw_href}' -> '{new_href}' in '{doc_path}'."
                        ),
                        source=raw_href,
                        target=new_href,
                    )
                )

    return _serialize_xml_utf8(root) if changed else doc_bytes


def fix_epub(
    input_path: Path | str,
    output_path: Path | str | None = None,
    *,
    in_place: bool = False,
    clean_toc: bool = False,
) -> FixReport:
    """Apply safe, deterministic Kindle-compatibility repairs to an EPUB archive.

    Repairs performed:
    1. Strips OS metadata junk (``.DS_Store``, ``__MACOSX/``, ``Thumbs.db``, ``._*``).
    2. Normalizes non-ASCII / NFD filenames to collision-safe ASCII and updates all
       references across OPF, NCX, NAV, XHTML, and CSS.
    3. Ensures explicit UTF-8 XML declarations on all XHTML/HTML documents.
    4. Repairs broken ``toc.ncx`` and ``nav.xhtml`` anchor targets when the target ID
       exists uniquely in another chapter.
    5. Repairs misaligned internal links and footnote back-links via global ID indexing.
    6. Optionally strips printed-PDF dot leaders and page numbers from TOC labels.
    7. Re-packages as a standards-compliant EPUB and runs a post-fix audit.

    Args:
        input_path: Source ``.epub`` file.
        output_path: Optional destination path (defaults to ``<stem>.fixed.epub``).
        in_place: When ``True``, atomically overwrites ``input_path``.
        clean_toc: When ``True``, strips trailing dot leaders and page numbers in TOC.

    Returns:
        A :class:`FixReport` detailing actions applied and before/after audits.
    """
    src = Path(input_path)
    dest = resolve_output_path(
        src,
        Path(output_path) if output_path is not None else None,
        in_place=in_place,
        suffix="fixed",
    )

    audit_before = audit_epub(src)
    archive = EpubArchive.from_path(src)
    actions: list[FixAction] = []

    # 1. Remove OS junk entries
    junk_members = [m for m in archive.files if is_os_junk(m)]
    for member in junk_members:
        del archive.files[member]
        actions.append(
            FixAction(
                kind="remove_os_junk",
                description=f"Removed OS metadata file '{member}'.",
                source=member,
            )
        )

    # 2. Identify OPF path from META-INF/container.xml
    container_bytes = archive.files.get("META-INF/container.xml")
    opf_path: str | None = None
    if container_bytes is not None:
        try:
            opf_path = extract_opf_path(container_bytes)
        except etree.XMLSyntaxError:
            opf_path = None

    # 3. Normalize non-ASCII / NFD filenames to safe ASCII
    taken_paths: set[str] = set(archive.files.keys())
    rename_map: dict[str, str] = {}
    nfc_rename_map: dict[str, str] = {}

    for member in list(archive.files.keys()):
        if member in {"mimetype", "META-INF/container.xml"}:
            continue
        if not _needs_filename_normalization(member):
            continue
        new_path = _to_safe_ascii_path(member, taken_paths)
        if new_path == member:
            continue
        taken_paths.add(new_path)
        rename_map[member] = new_path
        nfc_rename_map[unicodedata.normalize("NFC", member)] = new_path
        archive.files[new_path] = archive.files.pop(member)
        actions.append(
            FixAction(
                kind="rename_ascii",
                description=f"Normalized filename '{member}' -> '{new_path}'.",
                source=member,
                target=new_path,
            )
        )

    if rename_map:
        # Update container.xml if the OPF file itself was renamed
        if opf_path is not None:
            renamed_opf = _lookup_rename(opf_path, rename_map, nfc_rename_map)
            if renamed_opf is not None and container_bytes is not None:
                root_container = parse_xml(container_bytes)
                for elem in root_container.iter():
                    if local_name(elem.tag) == "rootfile":
                        elem.set("full-path", renamed_opf)
                archive.files["META-INF/container.xml"] = _serialize_xml_utf8(root_container)
                opf_path = renamed_opf

        # Rewrite references across OPF, NCX, XHTML/HTML, and CSS
        for member in list(archive.files.keys()):
            lower = member.lower()
            payload = archive.files[member]
            if member == opf_path or lower.endswith(".opf"):
                updated, _ = _rewrite_xml_references(
                    member, payload, rename_map, nfc_rename_map, is_opf=True
                )
                archive.files[member] = updated
            elif lower.endswith(".ncx"):
                updated, _ = _rewrite_xml_references(
                    member, payload, rename_map, nfc_rename_map, is_ncx=True
                )
                archive.files[member] = updated
            elif lower.endswith((".xhtml", ".html", ".htm")):
                updated, _ = _rewrite_xml_references(member, payload, rename_map, nfc_rename_map)
                archive.files[member] = updated
            elif lower.endswith(".css"):
                updated, _ = _rewrite_css_urls(member, payload, rename_map, nfc_rename_map)
                archive.files[member] = updated

    # 4. Parse OPF after renames to locate XHTML, NCX, and NAV documents
    opf_data = None
    if opf_path and opf_path in archive.files:
        try:
            opf_data = parse_opf(opf_path, archive.files[opf_path])
        except etree.XMLSyntaxError:
            opf_data = None

    xhtml_members: list[str] = []
    ncx_member: str | None = None
    nav_members: set[str] = set()

    if opf_data is not None:
        for item in opf_data.manifest:
            if item.full_path not in archive.files:
                continue
            if is_xhtml_media_type(item.media_type, item.full_path):
                xhtml_members.append(item.full_path)
            if item.media_type == "application/x-dtbncx+xml" or item.id == opf_data.toc_id:
                ncx_member = item.full_path
            if "nav" in (item.properties or "").split():
                nav_members.add(item.full_path)
    else:
        for member in archive.files:
            lower = member.lower()
            if lower.endswith((".xhtml", ".html", ".htm")):
                xhtml_members.append(member)
            elif lower.endswith(".ncx") and ncx_member is None:
                ncx_member = member

    # 5. Ensure UTF-8 XML declaration on all XHTML documents and index all anchor IDs
    ids_by_file: dict[str, set[str]] = {}
    id_locations: dict[str, list[str]] = defaultdict(list)

    for member in xhtml_members:
        updated_bytes, changed = ensure_utf8_xml_declaration(archive.files[member])
        if changed:
            archive.files[member] = updated_bytes
            actions.append(
                FixAction(
                    kind="add_xml_decl",
                    description=f"Added explicit UTF-8 XML declaration to '{member}'.",
                    source=member,
                )
            )
        doc_ids = extract_element_ids(archive.files[member])
        ids_by_file[member] = doc_ids
        for elem_id in doc_ids:
            id_locations[elem_id].append(member)

    # 6. Repair broken NCX & NAV targets (and optionally strip TOC dot leaders)
    if ncx_member is not None and ncx_member in archive.files:
        archive.files[ncx_member] = _repair_nav_and_clean_toc(
            ncx_member,
            archive.files[ncx_member],
            is_ncx=True,
            clean_toc=clean_toc,
            files=archive.files,
            ids_by_file=ids_by_file,
            id_locations=id_locations,
            actions=actions,
        )

    for nav_path in sorted(nav_members):
        if nav_path in archive.files:
            archive.files[nav_path] = _repair_nav_and_clean_toc(
                nav_path,
                archive.files[nav_path],
                is_ncx=False,
                clean_toc=clean_toc,
                files=archive.files,
                ids_by_file=ids_by_file,
                id_locations=id_locations,
                actions=actions,
            )

    # 7. Repair misaligned internal links / footnote back-links across XHTML chapters
    for member in xhtml_members:
        if member in nav_members:
            continue
        archive.files[member] = _repair_internal_links(
            member,
            archive.files[member],
            files=archive.files,
            ids_by_file=ids_by_file,
            id_locations=id_locations,
            actions=actions,
        )

    # 8. Write standards-compliant EPUB and run post-fix audit
    archive.write(dest, strip_os_junk=True)
    audit_after = audit_epub(dest)

    return FixReport(
        input_path=str(src),
        output_path=str(dest),
        actions=actions,
        audit_before=audit_before,
        audit_after=audit_after,
    )
