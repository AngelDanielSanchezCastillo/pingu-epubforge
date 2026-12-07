"""Repeated margin/watermark image cleaner with anchor-preserving DOM cleanup."""

from __future__ import annotations

import hashlib
import io
import posixpath
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from lxml import etree
from PIL import Image, UnidentifiedImageError

from pingu_epubforge.core.epub_io import EpubArchive, is_os_junk, resolve_output_path
from pingu_epubforge.core.models import (
    AnchorMigration,
    CleanReport,
    RepeatedImageCandidate,
    RepeatedTextCandidate,
)
from pingu_epubforge.core.text_cleanup import (
    epub_header_cluster_key,
    is_explicit_page_number,
    is_structural_heading_like,
    parse_bare_page_number,
)
from pingu_epubforge.core.xml_utils import (
    XHTML_NS,
    XLINK_NS,
    clean_toc_label,
    extract_opf_path,
    is_external_href,
    is_image_media_type,
    is_xhtml_media_type,
    local_name,
    parse_opf,
    parse_xml_lenient,
    resolve_epub_path,
    serialize_xml_utf8,
)
from pingu_epubforge.tools.auditor import audit_epub

_DEFAULT_MIN_PAGE_AREA = 600 * 800
_REMOVABLE_WRAPPERS = frozenset(
    {"p", "div", "span", "figure", "section", "aside", "header", "footer", "center"}
)
_BLOCK_PARENTS = frozenset({"body", "section", "div", "article", "main", "aside", "blockquote"})
_TEXT_HEADER_TAGS = frozenset({"p", "div", "header", "footer"})
_NON_LEAF_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "table",
        "ul",
        "ol",
        "section",
        "article",
        "blockquote",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "footer",
        "nav",
    }
)
_PROTECTED_INLINE_TAGS = frozenset({"a", "img", "svg", "image", "math", "video", "audio"})
_FRONTMATTER_NAME_TOKENS = ("cover", "titlepage", "title_page", "contents", "toc")


def _build_nfc_map(files: dict[str, bytes]) -> dict[str, str]:
    """Map NFC-normalized member paths to exact archive member names."""
    return {unicodedata.normalize("NFC", member): member for member in files}


def _resolve_member(target: str, files: dict[str, bytes], nfc_map: dict[str, str]) -> str | None:
    """Resolve an archive member path with NFC fallback."""
    if target in files:
        return target
    return nfc_map.get(unicodedata.normalize("NFC", target))


def _probe_dimensions(member: str, payload: bytes) -> tuple[int | None, int | None]:
    """Read pixel dimensions of a raster image using Pillow."""
    if posixpath.splitext(member.lower())[1] == ".svg":
        return None, None
    try:
        with Image.open(io.BytesIO(payload)) as img:
            return img.size
    except (UnidentifiedImageError, OSError):
        return None, None


def _count_image_references(
    archive: EpubArchive,
    xhtml_members: Sequence[str],
    nfc_map: dict[str, str],
) -> dict[str, int]:
    """Count total ``<img>`` and SVG ``<image>`` references per image member."""
    counts: dict[str, int] = defaultdict(int)
    xlink_href_attr = f"{{{XLINK_NS}}}href"

    for member in xhtml_members:
        root = parse_xml_lenient(archive.files[member])
        if root is None:
            continue
        for elem in root.iter():
            tag = local_name(elem.tag)
            if tag == "img":
                raw = elem.get("src", "").strip()
            elif tag == "image":
                raw = (elem.get(xlink_href_attr) or elem.get("href") or "").strip()
            else:
                continue
            if not raw or is_external_href(raw):
                continue
            target_path, _ = resolve_epub_path(member, raw)
            actual = _resolve_member(target_path, archive.files, nfc_map)
            if actual is not None:
                counts[actual] += 1

    return counts


def _is_effectively_empty(elem: etree._Element) -> bool:
    """Return ``True`` if an element has no child elements and no non-whitespace text."""
    if len(elem) > 0:
        return False
    return not (elem.text and elem.text.strip())


def _detach_preserving_tail(elem: etree._Element) -> None:
    """Remove ``elem`` from its parent while keeping any trailing ``elem.tail`` text."""
    parent = elem.getparent()
    if parent is None:
        return
    if elem.tail:
        prev = elem.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + elem.tail
        else:
            parent.text = (parent.text or "") + elem.tail
    parent.remove(elem)


def _make_safe_anchor(parent: etree._Element, anchor_id: str) -> etree._Element:
    """Create a valid empty anchor element matching the document namespace."""
    parent_tag = local_name(parent.tag)
    tag_name = "div" if parent_tag in _BLOCK_PARENTS else "span"
    if isinstance(parent.tag, str) and parent.tag.startswith("{"):
        ns = parent.tag.split("}", 1)[0][1:]
        full_tag = f"{{{ns}}}{tag_name}"
    else:
        full_tag = f"{{{XHTML_NS}}}{tag_name}" if parent_tag == "body" else tag_name
    anchor = etree.Element(full_tag)
    anchor.set("id", anchor_id)
    return anchor


def _remove_empty_wrapper_preserving_anchor(
    wrapper: etree._Element,
    file_path: str,
    migrations: list[AnchorMigration],
) -> tuple[etree._Element | None, int]:
    """Remove an empty wrapper element while preserving any ``id`` anchor attribute.

    Returns:
        ``(parent_to_recheck, removed_wrapper_count)``.
    """
    parent = wrapper.getparent()
    if parent is None:
        return None, 0

    tag = local_name(wrapper.tag)
    if tag not in _REMOVABLE_WRAPPERS or not _is_effectively_empty(wrapper):
        return None, 0

    anchor_id = wrapper.get("id")
    if not anchor_id:
        _detach_preserving_tail(wrapper)
        return parent, 1

    # Anchor preservation priority:
    # 1. Migrate `id` to the next sibling element if it does not already carry an `id`.
    next_sib = wrapper.getnext()
    if next_sib is not None and not next_sib.get("id"):
        next_sib.set("id", anchor_id)
        migrations.append(
            AnchorMigration(
                file_path=file_path,
                anchor_id=anchor_id,
                strategy="migrated_to_next_sibling",
            )
        )
        _detach_preserving_tail(wrapper)
        return parent, 1

    # 2. If there is no next sibling and parent is a non-body wrapper without `id`, migrate to it.
    parent_tag = local_name(parent.tag)
    if (
        next_sib is None
        and parent_tag not in {"body", "html"}
        and not parent.get("id")
        and len(parent) == 1
    ):
        parent.set("id", anchor_id)
        migrations.append(
            AnchorMigration(
                file_path=file_path,
                anchor_id=anchor_id,
                strategy="migrated_to_parent",
            )
        )
        _detach_preserving_tail(wrapper)
        return parent, 1

    # 3. Fallback: replace wrapper in place with a clean, lightweight empty anchor.
    idx = parent.index(wrapper)
    anchor_elem = _make_safe_anchor(parent, anchor_id)
    anchor_elem.tail = wrapper.tail
    parent.remove(wrapper)
    parent.insert(idx, anchor_elem)
    migrations.append(
        AnchorMigration(
            file_path=file_path,
            anchor_id=anchor_id,
            strategy="preserved_empty_anchor",
        )
    )
    return None, 1


def _clean_xhtml_dom(
    file_path: str,
    xml_bytes: bytes,
    target_images: set[str],
    files: dict[str, bytes],
    nfc_map: dict[str, str],
    migrations: list[AnchorMigration],
) -> tuple[bytes, int, int]:
    """Remove matching ``<img>`` / ``<image>`` tags and empty wrappers while keeping anchors.

    Returns:
        ``(updated_bytes, removed_img_tags, removed_empty_wrappers)``.
    """
    root = parse_xml_lenient(xml_bytes)
    if root is None:
        return xml_bytes, 0, 0

    xlink_href_attr = f"{{{XLINK_NS}}}href"
    nodes_to_remove: list[etree._Element] = []

    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag == "img":
            raw = elem.get("src", "").strip()
        elif tag == "image":
            raw = (elem.get(xlink_href_attr) or elem.get("href") or "").strip()
        else:
            continue
        if not raw or is_external_href(raw):
            continue
        resolved_path, _ = resolve_epub_path(file_path, raw)
        actual = _resolve_member(resolved_path, files, nfc_map)
        if actual is not None and actual in target_images:
            nodes_to_remove.append(elem)

    if not nodes_to_remove:
        return xml_bytes, 0, 0

    removed_tags = 0
    removed_wrappers = 0

    for img_elem in nodes_to_remove:
        parent = img_elem.getparent()
        if parent is None:
            continue

        img_id = img_elem.get("id")
        if img_id:
            if not parent.get("id") and local_name(parent.tag) in _REMOVABLE_WRAPPERS:
                parent.set("id", img_id)
                _detach_preserving_tail(img_elem)
            else:
                idx = parent.index(img_elem)
                anchor = _make_safe_anchor(parent, img_id)
                anchor.tail = img_elem.tail
                parent.remove(img_elem)
                parent.insert(idx, anchor)
                migrations.append(
                    AnchorMigration(
                        file_path=file_path,
                        anchor_id=img_id,
                        strategy="preserved_empty_anchor",
                    )
                )
        else:
            _detach_preserving_tail(img_elem)

        removed_tags += 1

        # Bubble upward through any wrapper elements that became empty.
        current: etree._Element | None = parent
        while current is not None:
            next_parent, count = _remove_empty_wrapper_preserving_anchor(
                current, file_path, migrations
            )
            removed_wrappers += count
            current = next_parent

    return serialize_xml_utf8(root), removed_tags, removed_wrappers


def _remove_manifest_items(
    opf_path: str,
    opf_bytes: bytes,
    removed_images: set[str],
    files: dict[str, bytes],
    nfc_map: dict[str, str],
) -> bytes:
    """Remove deleted image ``<item>`` entries from ``content.opf``."""
    root = parse_xml_lenient(opf_bytes)
    if root is None:
        return opf_bytes

    changed = False
    for elem in list(root.iter()):
        if local_name(elem.tag) != "item":
            continue
        raw_href = elem.get("href", "").strip()
        if not raw_href or is_external_href(raw_href):
            continue
        target_path, _ = resolve_epub_path(opf_path, raw_href)
        actual = _resolve_member(target_path, files, nfc_map)
        if target_path in removed_images or (actual is not None and actual in removed_images):
            parent = elem.getparent()
            if parent is not None:
                parent.remove(elem)
                changed = True

    return serialize_xml_utf8(root) if changed else opf_bytes


def _clean_navigation_labels(doc_bytes: bytes, *, is_ncx: bool) -> tuple[bytes, int]:
    """Strip printed-PDF dot leaders and page numbers from NCX or NAV labels."""
    root = parse_xml_lenient(doc_bytes)
    if root is None:
        return doc_bytes, 0

    cleaned_count = 0
    for elem in root.iter():
        tag = local_name(elem.tag)
        if is_ncx and tag == "text" and elem.text:
            parent = elem.getparent()
            if parent is not None and local_name(parent.tag) == "navLabel":
                updated = clean_toc_label(elem.text)
                if updated != elem.text:
                    elem.text = updated
                    cleaned_count += 1
        elif not is_ncx and tag == "a" and elem.text:
            updated = clean_toc_label(elem.text)
            if updated != elem.text:
                elem.text = updated
                cleaned_count += 1

    if cleaned_count == 0:
        return doc_bytes, 0
    return serialize_xml_utf8(root), cleaned_count


def _discover_candidates(
    archive: EpubArchive,
    media_type_by_path: dict[str, str],
    image_refs: dict[str, int],
    *,
    min_repeats: int,
    max_area_ratio: float | None,
    hashes: Sequence[str] | None,
) -> list[RepeatedImageCandidate]:
    """Group archive images by SHA-256 and evaluate cleanup eligibility."""
    image_records: list[tuple[str, str, int, int | None, int | None]] = []
    max_book_area = 0

    for member, payload in archive.files.items():
        if is_os_junk(member):
            continue
        mtype = media_type_by_path.get(member, "")
        if not is_image_media_type(mtype, member):
            continue
        digest = hashlib.sha256(payload).hexdigest()
        width, height = _probe_dimensions(member, payload)
        if width and height:
            max_book_area = max(max_book_area, width * height)
        image_records.append((member, digest, len(payload), width, height))

    by_hash: dict[str, list[tuple[str, int, int | None, int | None]]] = defaultdict(list)
    for member, digest, size_bytes, width, height in image_records:
        by_hash[digest].append((member, size_bytes, width, height))

    reference_area = max(max_book_area, _DEFAULT_MIN_PAGE_AREA)
    normalized_prefixes = [h.strip().lower() for h in hashes if h.strip()] if hashes else None

    candidates: list[RepeatedImageCandidate] = []
    for digest, group in by_hash.items():
        paths = [entry[0] for entry in group]
        copy_count = len(paths)
        total_refs = sum(image_refs.get(path, 0) for path in paths)
        effective_repeats = max(copy_count, total_refs)

        if effective_repeats < min_repeats:
            continue

        single_size = group[0][1]
        total_size = sum(entry[1] for entry in group)
        width, height = group[0][2], group[0][3]

        selected = True
        skip_reason: str | None = None

        if normalized_prefixes is not None:
            if not any(digest.startswith(prefix) for prefix in normalized_prefixes):
                selected = False
                skip_reason = "not_in_selected_hashes"
        elif (
            max_area_ratio is not None
            and width is not None
            and height is not None
            and (width * height) / reference_area > max_area_ratio
        ):
            selected = False
            skip_reason = "exceeds_max_area_ratio"

        candidates.append(
            RepeatedImageCandidate(
                sha256=digest,
                paths=paths,
                copy_count=copy_count,
                total_references=total_refs,
                width=width,
                height=height,
                single_size_bytes=single_size,
                total_size_bytes=total_size,
                selected=selected,
                skip_reason=skip_reason,
            )
        )

    candidates.sort(key=lambda c: c.total_size_bytes, reverse=True)
    return candidates


def _is_frontmatter_xhtml(member: str, nav_members: set[str]) -> bool:
    """Return ``True`` for navigation, cover, titlepage, or TOC documents to keep untouched."""
    if member in nav_members:
        return True
    base = posixpath.basename(member).lower()
    return any(tok in base for tok in _FRONTMATTER_NAME_TOKENS)


def _is_eligible_text_header_node(elem: etree._Element) -> bool:
    """Return ``True`` if ``elem`` is a leaf text block safe to inspect as a running header."""
    if local_name(elem.tag) not in _TEXT_HEADER_TAGS:
        return False
    for desc in elem.iter():
        if desc is elem:
            continue
        dtag = local_name(desc.tag)
        if dtag in _NON_LEAF_BLOCK_TAGS or dtag in _PROTECTED_INLINE_TAGS:
            return False
    return True


def _element_plain_text(elem: etree._Element) -> str:
    """Extract normalized whitespace-collapsed plain text from an element."""
    raw = "".join(str(chunk) for chunk in elem.itertext())
    return " ".join(raw.split()).strip()


def _collect_element_ids(elem: etree._Element) -> list[str]:
    """Collect all ``id`` attributes on ``elem`` and its descendants in document order."""
    ids: list[str] = []
    for node in elem.iter():
        node_id = node.get("id")
        if node_id:
            ids.append(node_id)
    return ids


def _remove_node_preserving_anchors(
    elem: etree._Element,
    file_path: str,
    migrations: list[AnchorMigration],
) -> None:
    """Remove ``elem`` while preserving all ``id`` attributes on it or its descendants."""
    parent = elem.getparent()
    if parent is None:
        return

    anchor_ids = _collect_element_ids(elem)
    if not anchor_ids:
        _detach_preserving_tail(elem)
        return

    remaining = list(anchor_ids)
    next_sib = elem.getnext()
    if next_sib is not None and not next_sib.get("id"):
        migrated_id = remaining.pop(0)
        next_sib.set("id", migrated_id)
        migrations.append(
            AnchorMigration(
                file_path=file_path,
                anchor_id=migrated_id,
                strategy="migrated_to_next_sibling",
            )
        )

    if not remaining:
        _detach_preserving_tail(elem)
        return

    idx = parent.index(elem)
    tail = elem.tail
    parent.remove(elem)
    for offset, extra_id in enumerate(remaining):
        anchor = _make_safe_anchor(parent, extra_id)
        if offset == len(remaining) - 1:
            anchor.tail = tail
        parent.insert(idx + offset, anchor)
        migrations.append(
            AnchorMigration(
                file_path=file_path,
                anchor_id=extra_id,
                strategy="preserved_empty_anchor",
            )
        )


def _discover_text_header_candidates(
    archive: EpubArchive,
    xhtml_members: Sequence[str],
    nav_members: set[str],
    *,
    min_repeats: int,
) -> tuple[list[RepeatedTextCandidate], set[str], bool, bool]:
    """Discover repeated running header/footer and page-number text candidates across XHTML files.

    Returns:
        ``(candidates, selected_header_keys, clean_explicit_page_nums, clean_bare_page_nums)``.
    """
    explicit_page_files: set[str] = set()
    explicit_page_count = 0
    explicit_page_sample = ""

    bare_page_values: list[int] = []
    bare_page_files: set[str] = set()
    bare_page_sample = ""

    header_counts: dict[str, int] = defaultdict(int)
    header_files: dict[str, set[str]] = defaultdict(set)
    header_samples: dict[str, str] = {}

    for member in xhtml_members:
        if _is_frontmatter_xhtml(member, nav_members):
            continue
        root = parse_xml_lenient(archive.files[member])
        if root is None:
            continue
        for elem in root.iter():
            if not _is_eligible_text_header_node(elem):
                continue
            txt = _element_plain_text(elem)
            if not txt:
                continue

            if is_explicit_page_number(txt):
                explicit_page_count += 1
                explicit_page_files.add(member)
                if not explicit_page_sample:
                    explicit_page_sample = txt
                continue

            bare_val = parse_bare_page_number(txt)
            if bare_val is not None:
                # Ignore isolated copyright/calendar years unless part of a dense page sequence.
                if not (1900 <= bare_val <= 2099):
                    bare_page_values.append(bare_val)
                    bare_page_files.add(member)
                    if not bare_page_sample:
                        bare_page_sample = txt
                continue

            key = epub_header_cluster_key(txt)
            if key is not None:
                header_counts[key] += 1
                header_files[key].add(member)
                if key not in header_samples:
                    header_samples[key] = txt

    candidates: list[RepeatedTextCandidate] = []
    selected_header_keys: set[str] = set()

    clean_explicit_page_nums = explicit_page_count >= 2
    if explicit_page_count >= 2:
        candidates.append(
            RepeatedTextCandidate(
                pattern="page_number_labeled",
                sample_text=explicit_page_sample,
                kind="page_number",
                occurrences=explicit_page_count,
                files_affected=len(explicit_page_files),
                selected=True,
            )
        )

    distinct_bare = len(set(bare_page_values))
    clean_bare_page_nums = distinct_bare >= 3 and len(bare_page_values) >= 3
    if clean_bare_page_nums:
        candidates.append(
            RepeatedTextCandidate(
                pattern="page_number_bare",
                sample_text=bare_page_sample,
                kind="page_number",
                occurrences=len(bare_page_values),
                files_affected=len(bare_page_files),
                selected=True,
            )
        )

    for key, count in header_counts.items():
        if count < min_repeats:
            continue
        sample = header_samples[key]
        display_pat = key.split(":", 1)[1] if ":" in key else key
        selected_header_keys.add(key)
        candidates.append(
            RepeatedTextCandidate(
                pattern=display_pat,
                sample_text=sample,
                kind="repeated_header_footer",
                occurrences=count,
                files_affected=len(header_files[key]),
                selected=True,
            )
        )

    candidates.sort(key=lambda c: c.occurrences, reverse=True)
    return candidates, selected_header_keys, clean_explicit_page_nums, clean_bare_page_nums


def _clean_xhtml_text_headers(
    file_path: str,
    xml_bytes: bytes,
    *,
    selected_header_keys: set[str],
    clean_explicit_page_nums: bool,
    clean_bare_page_nums: bool,
    seen_structural_keys: set[str],
    migrations: list[AnchorMigration],
) -> tuple[bytes, int]:
    """Remove selected running header/footer and page-number text nodes while preserving anchors."""
    root = parse_xml_lenient(xml_bytes)
    if root is None:
        return xml_bytes, 0

    has_heading = any(local_name(el.tag) in {"h1", "h2"} for el in root.iter())
    nodes_to_remove: list[etree._Element] = []

    for elem in root.iter():
        if not _is_eligible_text_header_node(elem):
            continue
        txt = _element_plain_text(elem)
        if not txt:
            continue

        if clean_explicit_page_nums and is_explicit_page_number(txt):
            nodes_to_remove.append(elem)
            continue

        if clean_bare_page_nums:
            bare_val = parse_bare_page_number(txt)
            if bare_val is not None and not (1900 <= bare_val <= 2099):
                nodes_to_remove.append(elem)
                continue

        key = epub_header_cluster_key(txt)
        if key is not None and key in selected_header_keys:
            # If the repeated running header starts with a structural chapter keyword and this
            # document has no <h1>/<h2>, keep the very first occurrence as the chapter title.
            if (
                not has_heading
                and is_structural_heading_like(txt)
                and key not in seen_structural_keys
            ):
                seen_structural_keys.add(key)
                continue
            nodes_to_remove.append(elem)

    if not nodes_to_remove:
        return xml_bytes, 0

    for node in nodes_to_remove:
        _remove_node_preserving_anchors(node, file_path, migrations)

    return serialize_xml_utf8(root), len(nodes_to_remove)


def clean_epub(
    input_path: Path | str,
    output_path: Path | str | None = None,
    *,
    in_place: bool = False,
    dry_run: bool = False,
    min_repeats: int = 5,
    max_area_ratio: float | None = 0.5,
    hashes: Sequence[str] | None = None,
    clean_toc: bool = False,
    clean_images: bool = True,
    clean_text_headers: bool = False,
) -> CleanReport:
    """Detect and safely remove repeated margin/watermark images from an EPUB.

    Preserves chapter/page anchor ``id`` attributes (such as ``<p id="page_9">``)
    referenced by ``toc.ncx`` or internal links by migrating them to the next
    sibling element (or keeping a lightweight empty anchor when needed).

    Args:
        input_path: Source ``.epub`` file.
        output_path: Destination EPUB path (defaults to ``<stem>.cleaned.epub``).
        in_place: When ``True``, atomically overwrites ``input_path``.
        dry_run: When ``True``, inspects and returns candidate groups without
            modifying or writing any files.
        min_repeats: Minimum copy count or HTML reference count for an image
            hash to be treated as repeated (default ``5``).
        max_area_ratio: Optional safeguard ratio relative to a full-page image
            (default ``0.5``) preventing full-page illustrations from being
            deleted accidentally. Pass ``None`` to disable.
        hashes: Optional sequence of SHA-256 hex prefixes to target explicitly.
        clean_toc: When ``True``, also strips trailing printed-PDF dot leaders
            and page numbers from ``toc.ncx`` and ``nav.xhtml`` labels.

    Returns:
        A :class:`CleanReport` summarizing candidates, removed files/tags,
        migrated anchors, and post-clean audit (when not ``dry_run``).
    """
    if min_repeats < 2:
        raise ValueError("min_repeats must be at least 2.")
    if max_area_ratio is not None and not (0.0 < max_area_ratio <= 1.0):
        raise ValueError("max_area_ratio must be in the range (0, 1].")

    src = Path(input_path)
    dest: Path | None = None
    if not dry_run:
        dest = resolve_output_path(
            src,
            Path(output_path) if output_path is not None else None,
            in_place=in_place,
            suffix="cleaned",
        )

    archive = EpubArchive.from_path(src)
    nfc_map = _build_nfc_map(archive.files)

    # Locate OPF, XHTML, NCX, and NAV documents
    opf_path: str | None = None
    container_bytes = archive.files.get("META-INF/container.xml")
    if container_bytes is not None:
        try:
            opf_path = extract_opf_path(container_bytes)
        except etree.XMLSyntaxError:
            opf_path = None

    opf_data = None
    if opf_path and opf_path in archive.files:
        try:
            opf_data = parse_opf(opf_path, archive.files[opf_path])
        except etree.XMLSyntaxError:
            opf_data = None

    media_type_by_path: dict[str, str] = {}
    xhtml_members: list[str] = []
    ncx_member: str | None = None
    nav_members: set[str] = set()

    if opf_data is not None:
        for item in opf_data.manifest:
            actual = _resolve_member(item.full_path, archive.files, nfc_map)
            if actual is None:
                continue
            media_type_by_path[actual] = item.media_type
            if is_xhtml_media_type(item.media_type, actual):
                xhtml_members.append(actual)
            if item.media_type == "application/x-dtbncx+xml" or item.id == opf_data.toc_id:
                ncx_member = actual
            if "nav" in (item.properties or "").split():
                nav_members.add(actual)
    else:
        for member in archive.files:
            lower = member.lower()
            if lower.endswith((".xhtml", ".html", ".htm")):
                xhtml_members.append(member)
            elif lower.endswith(".ncx") and ncx_member is None:
                ncx_member = member

    image_refs = _count_image_references(archive, xhtml_members, nfc_map) if clean_images else {}
    candidates = (
        _discover_candidates(
            archive,
            media_type_by_path,
            image_refs,
            min_repeats=min_repeats,
            max_area_ratio=max_area_ratio,
            hashes=hashes,
        )
        if clean_images
        else []
    )

    text_candidates: list[RepeatedTextCandidate] = []
    selected_header_keys: set[str] = set()
    clean_explicit_page_nums = False
    clean_bare_page_nums = False
    if clean_text_headers:
        (
            text_candidates,
            selected_header_keys,
            clean_explicit_page_nums,
            clean_bare_page_nums,
        ) = _discover_text_header_candidates(
            archive,
            xhtml_members,
            nav_members,
            min_repeats=min_repeats,
        )

    selected_paths: set[str] = set()
    projected_bytes = 0
    for cand in candidates:
        if cand.selected:
            selected_paths.update(cand.paths)
            projected_bytes += cand.total_size_bytes

    if dry_run:
        return CleanReport(
            input_path=str(src),
            output_path=None,
            dry_run=True,
            min_repeats=min_repeats,
            max_area_ratio=max_area_ratio,
            candidates=candidates,
            removed_image_files=sorted(selected_paths),
            removed_img_tags=sum(c.total_references for c in candidates if c.selected),
            removed_empty_wrappers=0,
            migrated_anchors=[],
            cleaned_toc_labels=0,
            bytes_removed=projected_bytes,
            audit_after=None,
            text_candidates=text_candidates,
            removed_text_nodes=sum(c.occurrences for c in text_candidates if c.selected),
        )

    # Apply anchor-preserving DOM cleanup across all XHTML/HTML documents
    migrations: list[AnchorMigration] = []
    total_removed_tags = 0
    total_removed_wrappers = 0
    total_removed_text_nodes = 0

    if selected_paths:
        for member in xhtml_members:
            updated, tag_count, wrapper_count = _clean_xhtml_dom(
                member,
                archive.files[member],
                selected_paths,
                archive.files,
                nfc_map,
                migrations,
            )
            if tag_count > 0:
                archive.files[member] = updated
                total_removed_tags += tag_count
                total_removed_wrappers += wrapper_count

        # Update OPF manifest before deleting files so resolution still works cleanly
        if opf_path is not None and opf_path in archive.files:
            archive.files[opf_path] = _remove_manifest_items(
                opf_path,
                archive.files[opf_path],
                selected_paths,
                archive.files,
                nfc_map,
            )

        for img_path in selected_paths:
            archive.files.pop(img_path, None)

    if clean_text_headers and (
        selected_header_keys or clean_explicit_page_nums or clean_bare_page_nums
    ):
        seen_structural_keys: set[str] = set()
        for member in xhtml_members:
            if _is_frontmatter_xhtml(member, nav_members):
                continue
            updated, removed_count = _clean_xhtml_text_headers(
                member,
                archive.files[member],
                selected_header_keys=selected_header_keys,
                clean_explicit_page_nums=clean_explicit_page_nums,
                clean_bare_page_nums=clean_bare_page_nums,
                seen_structural_keys=seen_structural_keys,
                migrations=migrations,
            )
            if removed_count > 0:
                archive.files[member] = updated
                total_removed_text_nodes += removed_count

    cleaned_toc_labels = 0
    if clean_toc:
        if ncx_member is not None and ncx_member in archive.files:
            updated_ncx, count = _clean_navigation_labels(archive.files[ncx_member], is_ncx=True)
            archive.files[ncx_member] = updated_ncx
            cleaned_toc_labels += count
        for nav_path in sorted(nav_members):
            if nav_path in archive.files:
                updated_nav, count = _clean_navigation_labels(archive.files[nav_path], is_ncx=False)
                archive.files[nav_path] = updated_nav
                cleaned_toc_labels += count

    assert dest is not None
    archive.write(dest, strip_os_junk=True)
    audit_after = audit_epub(dest)

    return CleanReport(
        input_path=str(src),
        output_path=str(dest),
        dry_run=False,
        min_repeats=min_repeats,
        max_area_ratio=max_area_ratio,
        candidates=candidates,
        removed_image_files=sorted(selected_paths),
        removed_img_tags=total_removed_tags,
        removed_empty_wrappers=total_removed_wrappers,
        migrated_anchors=migrations,
        cleaned_toc_labels=cleaned_toc_labels,
        bytes_removed=projected_bytes,
        audit_after=audit_after,
        text_candidates=text_candidates,
        removed_text_nodes=total_removed_text_nodes,
    )
