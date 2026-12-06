"""Deterministic structural repairs for Send to Kindle and e-reader compatibility."""

from __future__ import annotations

import datetime
import posixpath
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from lxml import etree
from lxml import html as lxml_html

from pingu_epubforge.core.cover_utils import (
    DEFAULT_COVER_SIZE,
    normalize_epub_cover,
    normalize_epub_illustrations,
    parse_cover_size,
    set_epub_cover_from_file,
)
from pingu_epubforge.core.epub_io import EpubArchive, is_os_junk, resolve_output_path
from pingu_epubforge.core.layout_utils import normalize_epub_layout
from pingu_epubforge.core.models import FixAction, FixReport, LandscapeRotateMode, TocPageMode
from pingu_epubforge.core.toc_utils import (
    apply_toc_page_mode_to_epub,
    ensure_epub_title_page,
)
from pingu_epubforge.core.xml_utils import (
    OPF_NS,
    XLINK_NS,
    clean_toc_label,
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
    serialize_xml_utf8,
)
from pingu_epubforge.tools.auditor import audit_epub

_UNSAFE_ASCII_RE = re.compile(r"[^A-Za-z0-9._-]+")
_CSS_URL_RE = re.compile(r"""url\(\s*(['"]?)([^'")]+)\1\s*\)""", re.IGNORECASE)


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
    return serialize_xml_utf8(root), True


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
                    cleaned = clean_toc_label(elem.text)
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
                cleaned = clean_toc_label(elem.text)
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

    return serialize_xml_utf8(root) if changed else doc_bytes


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

    return serialize_xml_utf8(root) if changed else doc_bytes


def _repair_malformed_xhtml(doc_bytes: bytes) -> tuple[bytes, bool]:
    """Repair HTML4/malformed XHTML (e.g. unclosed ``<img>``/``<br>``) into valid XHTML.

    Only mutates the document if strict XML parsing fails, and verifies that the
    repaired output parses cleanly with the strict XML parser.
    """
    try:
        parse_xml(doc_bytes)
        return doc_bytes, False
    except etree.XMLSyntaxError:
        pass

    try:
        decoded = doc_bytes.decode("utf-8")
    except UnicodeDecodeError:
        decoded = doc_bytes.decode("latin-1")

    # Strip existing XML declaration before HTML5/HTML4 lenient parsing.
    cleaned_input = re.sub(r"^\s*<\?xml\b[^?]*\?>\s*", "", decoded, count=1, flags=re.IGNORECASE)
    try:
        parsed = lxml_html.fromstring(cleaned_input)
    except etree.LxmlError:
        return doc_bytes, False

    if local_name(parsed.tag).lower() == "html" and "xmlns" not in parsed.attrib:
        parsed.set("xmlns", "http://www.w3.org/1999/xhtml")

    repaired = serialize_xml_utf8(parsed)
    try:
        parse_xml(repaired)
    except etree.XMLSyntaxError:
        return doc_bytes, False
    return repaired, True


def _repair_opf_schema(
    archive: EpubArchive,
    opf_path: str | None,
    actions: list[FixAction],
) -> None:
    """Repair EPUB 2 / EPUB 3 OPF schema violations rejected by Send to Kindle.

    - On EPUB 2.0 packages: removes illegal EPUB 3 ``properties`` attributes on ``<item>``.
    - On EPUB 3.x packages: ensures ``<meta property="dcterms:modified">`` exists and
      ensures XHTML manifest items containing inline ``<svg>`` declare ``properties="svg"``.
    """
    if not opf_path or opf_path not in archive.files:
        return
    root = parse_xml_lenient(archive.files[opf_path])
    if root is None:
        return

    version = (root.get("version") or "2.0").strip()
    changed = False

    if version.startswith("2"):
        removed_props = 0
        for elem in root.iter():
            if local_name(elem.tag) == "item" and "properties" in elem.attrib:
                del elem.attrib["properties"]
                removed_props += 1
                changed = True
        if removed_props > 0:
            actions.append(
                FixAction(
                    kind="repair_opf_schema",
                    description=(
                        f"Removed EPUB 3-only properties attribute from {removed_props} "
                        f"EPUB 2.0 manifest item(s) in '{opf_path}'."
                    ),
                    source=opf_path,
                )
            )
    elif version.startswith("3"):
        metadata_elem: etree._Element | None = None
        has_modified = False
        svg_props_added = 0

        for elem in root.iter():
            tag = local_name(elem.tag)
            if tag == "metadata" and metadata_elem is None:
                metadata_elem = elem
            elif (
                tag == "meta"
                and (elem.get("property") or "").strip() == "dcterms:modified"
                and (elem.text or "").strip()
            ):
                has_modified = True
            elif tag == "item":
                mtype = (elem.get("media-type") or "").strip()
                href = (elem.get("href") or "").strip()
                if not href or not is_xhtml_media_type(mtype, href):
                    continue
                full_path, _ = resolve_epub_path(opf_path, href)
                payload = archive.files.get(full_path)
                if payload is not None and b"<svg" in payload.lower():
                    props = (elem.get("properties") or "").split()
                    if "svg" not in props:
                        props.append("svg")
                        elem.set("properties", " ".join(props))
                        svg_props_added += 1
                        changed = True

        if not has_modified and metadata_elem is not None:
            ns = (
                metadata_elem.tag.split("}", 1)[0][1:]
                if isinstance(metadata_elem.tag, str) and metadata_elem.tag.startswith("{")
                else OPF_NS
            )
            mod_el = etree.SubElement(metadata_elem, f"{{{ns}}}meta")
            mod_el.set("property", "dcterms:modified")
            mod_el.text = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            changed = True
            actions.append(
                FixAction(
                    kind="repair_opf_schema",
                    description=f"Added missing EPUB 3 dcterms:modified timestamp to '{opf_path}'.",
                    source=opf_path,
                )
            )

        if svg_props_added > 0:
            actions.append(
                FixAction(
                    kind="repair_opf_schema",
                    description=(
                        f'Added properties="svg" to {svg_props_added} EPUB 3 manifest item(s) '
                        f"in '{opf_path}'."
                    ),
                    source=opf_path,
                )
            )

    if changed:
        archive.files[opf_path] = serialize_xml_utf8(root)


def fix_epub(
    input_path: Path | str,
    output_path: Path | str | None = None,
    *,
    in_place: bool = False,
    clean_toc: bool = False,
    cover_size: str | None = DEFAULT_COVER_SIZE,
    cover_image: Path | str | None = None,
    fit_illustrations: bool = False,
    rotate_landscape: LandscapeRotateMode | str = LandscapeRotateMode.NONE,
    normalize_layout: bool = False,
    toc_page: TocPageMode | str = TocPageMode.NONE,
    toc_title: str | None = None,
    title_page: bool = False,
    rebuild_inline_toc: bool | None = None,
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
    parse_cover_size(cover_size)
    try:
        resolved_toc_page = TocPageMode(toc_page)
    except ValueError as exc:
        valid_toc_modes = ", ".join(m.value for m in TocPageMode)
        raise ValueError(
            f"Invalid toc_page mode {toc_page!r}; expected one of: {valid_toc_modes}."
        ) from exc
    try:
        resolved_rotate_landscape = LandscapeRotateMode(rotate_landscape)
    except ValueError as exc:
        valid_rot_modes = ", ".join(m.value for m in LandscapeRotateMode)
        raise ValueError(
            f"Invalid rotate_landscape mode {rotate_landscape!r}; "
            f"expected one of: {valid_rot_modes}."
        ) from exc
    if rebuild_inline_toc is not None:
        resolved_toc_page = TocPageMode.INLINE if rebuild_inline_toc else TocPageMode.NONE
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
                archive.files["META-INF/container.xml"] = serialize_xml_utf8(root_container)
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

    # 5. Repair malformed XHTML, ensure UTF-8 XML declaration, and index all anchor IDs
    ids_by_file: dict[str, set[str]] = {}
    id_locations: dict[str, list[str]] = defaultdict(list)

    for member in xhtml_members:
        repaired_xml, xml_fixed = _repair_malformed_xhtml(archive.files[member])
        if xml_fixed:
            archive.files[member] = repaired_xml
            actions.append(
                FixAction(
                    kind="repair_malformed_xhtml",
                    description=f"Repaired malformed HTML/XHTML markup in '{member}'.",
                    source=member,
                )
            )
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

    # 8. Replace or normalize cover aspect ratio & ensure EPUB 2 + EPUB 3 cover declarations
    if cover_image is not None:
        cover_modified, cover_path, cover_dims = set_epub_cover_from_file(
            archive,
            opf_path,
            cover_image,
            cover_size=cover_size,
        )
    else:
        cover_modified, cover_path, cover_dims = normalize_epub_cover(
            archive,
            opf_path,
            cover_size=cover_size,
        )
    if cover_modified and cover_path is not None:
        dims_note = f" ({cover_dims[0]}x{cover_dims[1]})" if cover_dims else ""
        actions.append(
            FixAction(
                kind="normalize_cover",
                description=f"Normalized cover and OPF metadata for '{cover_path}'{dims_note}.",
                source=cover_path,
            )
        )

    # 9. Center standalone full-page illustrations and optionally rotate/fit them
    centered_count, adjusted_count = normalize_epub_illustrations(
        archive,
        opf_path,
        cover_size=cover_size,
        fit_portrait=fit_illustrations,
        rotate_landscape=resolved_rotate_landscape,
    )
    if centered_count > 0:
        actions.append(
            FixAction(
                kind="align_illustrations",
                description=(
                    f"Centered {centered_count} standalone illustration(s) "
                    f"({adjusted_count} rotated/fitted to 3:4 screen ratio)."
                ),
            )
        )

    # 10. Optional CSS layout normalization (Word/Calibre CSS-table dialogues & giant indents)
    if normalize_layout:
        css_files_mod, rules_mod = normalize_epub_layout(archive)
        if rules_mod > 0:
            actions.append(
                FixAction(
                    kind="normalize_layout",
                    description=(
                        f"Normalized {rules_mod} CSS layout rule(s) across "
                        f"{css_files_mod} stylesheet(s)."
                    ),
                )
            )

    # 10b. Optional standalone title page creation (non-destructive if already present)
    if title_page:
        created_tp, tp_path = ensure_epub_title_page(archive, opf_path)
        if created_tp and tp_path is not None:
            actions.append(
                FixAction(
                    kind="add_title_page",
                    description=f"Added centered standalone title page '{tp_path}'.",
                    target=tp_path,
                )
            )

    # 10c. Optional HTML TOC page rebuild / standalone creation
    toc_page_title: str | None = None
    toc_title_fallback_used = False
    if resolved_toc_page is not TocPageMode.NONE:
        toc_blocks, toc_linked, toc_page_title, toc_title_fallback_used, toc_files = (
            apply_toc_page_mode_to_epub(
                archive,
                opf_path,
                mode=resolved_toc_page,
                toc_title=toc_title,
            )
        )
        if toc_blocks > 0:
            kind = (
                "add_toc_page"
                if resolved_toc_page is TocPageMode.STANDALONE
                else "rebuild_inline_toc"
            )
            actions.append(
                FixAction(
                    kind=kind,
                    description=(
                        f"Processed {toc_blocks} HTML TOC block(s) ({toc_linked} entry link(s), "
                        f"mode={resolved_toc_page.value}) across {len(toc_files)} XHTML file(s)."
                    ),
                    source=", ".join(toc_files),
                )
            )

    # 11. Repair EPUB 2/3 OPF schema compliance (properties / dcterms:modified / svg)
    _repair_opf_schema(archive, opf_path, actions)

    # 12. Write standards-compliant EPUB and run post-fix audit
    archive.write(dest, strip_os_junk=True)
    audit_after = audit_epub(dest)

    return FixReport(
        input_path=str(src),
        output_path=str(dest),
        actions=actions,
        audit_before=audit_before,
        audit_after=audit_after,
        toc_page_title=toc_page_title,
        toc_title_fallback_used=toc_title_fallback_used,
    )
