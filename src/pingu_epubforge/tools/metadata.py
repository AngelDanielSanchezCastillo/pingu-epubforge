"""Read and update EPUB Dublin Core and series metadata safely."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from lxml import etree

from pingu_epubforge.core.epub_io import EpubArchive, resolve_output_path
from pingu_epubforge.core.models import EpubMetadata, MetadataReport
from pingu_epubforge.core.xml_utils import (
    DC_NS,
    OPF_NS,
    extract_opf_path,
    local_name,
    parse_opf,
    parse_xml_lenient,
    serialize_xml_utf8,
)
from pingu_epubforge.tools.auditor import audit_epub


def _parse_metadata_from_opf(opf_bytes: bytes) -> EpubMetadata:
    """Extract Dublin Core and series metadata fields from ``content.opf`` bytes."""
    root = parse_xml_lenient(opf_bytes)
    if root is None:
        return EpubMetadata()

    meta_el = next((el for el in root.iter() if local_name(el.tag) == "metadata"), None)
    if meta_el is None:
        return EpubMetadata()

    title: str | None = None
    author: str | None = None
    language: str | None = None
    publisher: str | None = None
    date_val: str | None = None
    description: str | None = None
    identifier: str | None = None
    subjects: list[str] = []
    series: str | None = None
    series_index: str | None = None

    for el in meta_el:
        tag = local_name(el.tag)
        text = (el.text or "").strip()
        if tag == "title" and title is None and text:
            title = text
        elif tag == "creator" and author is None and text:
            author = text
        elif tag == "language" and language is None and text:
            language = text
        elif tag == "publisher" and publisher is None and text:
            publisher = text
        elif tag == "date" and date_val is None and text:
            date_val = text
        elif tag == "description" and description is None and text:
            description = text
        elif tag == "identifier" and identifier is None and text:
            identifier = text
        elif tag == "subject" and text:
            subjects.append(text)
        elif tag == "meta":
            name_attr = (el.get("name") or "").strip().lower()
            prop_attr = (el.get("property") or "").strip().lower()
            content_attr = (el.get("content") or "").strip()
            if name_attr == "calibre:series" and content_attr and series is None:
                series = content_attr
            elif name_attr == "calibre:series_index" and content_attr and series_index is None:
                series_index = content_attr
            elif prop_attr == "belongs-to-collection" and text:
                series = text
            elif prop_attr == "group-position" and text:
                series_index = text

    return EpubMetadata(
        title=title,
        author=author,
        language=language,
        publisher=publisher,
        date=date_val,
        description=description,
        subjects=subjects,
        identifier=identifier,
        series=series,
        series_index=series_index,
    )


def _set_or_create_dc(meta_el: etree._Element, dc_tag: str, value: str) -> None:
    """Update the first matching Dublin Core element or create one in ``meta_el``."""
    existing = next((el for el in meta_el if local_name(el.tag) == dc_tag), None)
    if existing is not None:
        existing.text = value
        return
    new_el = etree.SubElement(meta_el, f"{{{DC_NS}}}{dc_tag}")
    new_el.text = value


def _opf_ns_for(meta_el: etree._Element) -> str:
    """Determine the OPF namespace URI used on ``meta_el``."""
    if isinstance(meta_el.tag, str) and meta_el.tag.startswith("{"):
        return meta_el.tag.split("}", 1)[0][1:]
    return OPF_NS


def _set_series_metadata(
    meta_el: etree._Element,
    *,
    series: str | None,
    series_index: str | None,
) -> None:
    """Write both Calibre (EPUB 2) and EPUB 3 collection series metadata."""
    opf_ns = _opf_ns_for(meta_el)

    if series is not None:
        # Remove existing series declarations before writing canonical ones.
        for el in list(meta_el):
            if local_name(el.tag) != "meta":
                continue
            name_attr = (el.get("name") or "").strip().lower()
            prop_attr = (el.get("property") or "").strip().lower()
            if name_attr == "calibre:series" or prop_attr == "belongs-to-collection":
                meta_el.remove(el)
        if series.strip():
            cal_s = etree.SubElement(meta_el, f"{{{opf_ns}}}meta")
            cal_s.set("name", "calibre:series")
            cal_s.set("content", series.strip())

            e3_s = etree.SubElement(meta_el, f"{{{opf_ns}}}meta")
            e3_s.set("property", "belongs-to-collection")
            e3_s.set("id", "series-collection")
            e3_s.text = series.strip()

    if series_index is not None:
        for el in list(meta_el):
            if local_name(el.tag) != "meta":
                continue
            name_attr = (el.get("name") or "").strip().lower()
            prop_attr = (el.get("property") or "").strip().lower()
            if name_attr == "calibre:series_index" or prop_attr == "group-position":
                meta_el.remove(el)
        if series_index.strip():
            cal_i = etree.SubElement(meta_el, f"{{{opf_ns}}}meta")
            cal_i.set("name", "calibre:series_index")
            cal_i.set("content", series_index.strip())

            e3_i = etree.SubElement(meta_el, f"{{{opf_ns}}}meta")
            e3_i.set("refines", "#series-collection")
            e3_i.set("property", "group-position")
            e3_i.text = series_index.strip()


def _sync_navigation_title(archive: EpubArchive, opf_path: str, new_title: str) -> None:
    """Synchronize ``<docTitle><text>`` in ``toc.ncx`` when the book title changes."""
    try:
        opf_data = parse_opf(opf_path, archive.files[opf_path])
    except etree.XMLSyntaxError:
        return

    ncx_item = opf_data.manifest_by_id.get(opf_data.toc_id) if opf_data.toc_id else None
    if ncx_item is None:
        ncx_item = next(
            (i for i in opf_data.manifest if i.media_type == "application/x-dtbncx+xml"),
            None,
        )
    if ncx_item is None or ncx_item.full_path not in archive.files:
        return

    root = parse_xml_lenient(archive.files[ncx_item.full_path])
    if root is None:
        return
    for el in root.iter():
        if local_name(el.tag) == "docTitle":
            text_el = next((c for c in el if local_name(c.tag) == "text"), None)
            if text_el is not None:
                text_el.text = new_title
                archive.files[ncx_item.full_path] = serialize_xml_utf8(root)
                return


def apply_metadata_to_archive(
    archive: EpubArchive,
    opf_path: str | None,
    *,
    title: str | None = None,
    author: str | None = None,
    language: str | None = None,
    publisher: str | None = None,
    date: str | None = None,
    description: str | None = None,
    subjects: Sequence[str] | None = None,
    clear_subjects: bool = False,
    identifier: str | None = None,
    series: str | None = None,
    series_index: str | None = None,
) -> tuple[list[str], EpubMetadata, EpubMetadata]:
    """Apply explicit metadata updates to ``archive`` in memory.

    Any argument left as ``None`` preserves the existing EPUB metadata value.
    Returns ``(updated_fields, metadata_before, metadata_after)``.
    """
    if not opf_path or opf_path not in archive.files:
        raise ValueError("EPUB does not contain a valid content.opf package document.")

    opf_bytes = archive.files[opf_path]
    before = _parse_metadata_from_opf(opf_bytes)
    root = parse_xml_lenient(opf_bytes)
    if root is None:
        raise ValueError(f"Malformed OPF package document: '{opf_path}'.")

    meta_el = next((el for el in root.iter() if local_name(el.tag) == "metadata"), None)
    if meta_el is None:
        opf_ns = _opf_ns_for(root)
        meta_el = etree.Element(f"{{{opf_ns}}}metadata", nsmap={"dc": DC_NS})
        root.insert(0, meta_el)

    updated: list[str] = []

    if title is not None:
        _set_or_create_dc(meta_el, "title", title.strip())
        updated.append("title")
    if author is not None:
        _set_or_create_dc(meta_el, "creator", author.strip())
        updated.append("author")
    if language is not None:
        _set_or_create_dc(meta_el, "language", language.strip())
        updated.append("language")
    if publisher is not None:
        _set_or_create_dc(meta_el, "publisher", publisher.strip())
        updated.append("publisher")
    if date is not None:
        _set_or_create_dc(meta_el, "date", date.strip())
        updated.append("date")
    if description is not None:
        _set_or_create_dc(meta_el, "description", description.strip())
        updated.append("description")
    if identifier is not None:
        _set_or_create_dc(meta_el, "identifier", identifier.strip())
        updated.append("identifier")

    if clear_subjects or subjects is not None:
        for el in list(meta_el):
            if local_name(el.tag) == "subject":
                meta_el.remove(el)
        if subjects:
            for subj in subjects:
                cleaned = subj.strip()
                if cleaned:
                    el = etree.SubElement(meta_el, f"{{{DC_NS}}}subject")
                    el.text = cleaned
        updated.append("subjects")

    if series is not None or series_index is not None:
        _set_series_metadata(meta_el, series=series, series_index=series_index)
        if series is not None:
            updated.append("series")
        if series_index is not None:
            updated.append("series_index")

    if updated:
        archive.files[opf_path] = serialize_xml_utf8(root)
        if title is not None:
            _sync_navigation_title(archive, opf_path, title.strip())

    after = _parse_metadata_from_opf(archive.files[opf_path])
    return updated, before, after


def read_epub_metadata(epub_path: Path | str) -> EpubMetadata:
    """Read Dublin Core and series metadata from an existing EPUB file."""
    archive = EpubArchive.from_path(Path(epub_path))
    container_bytes = archive.files.get("META-INF/container.xml")
    if container_bytes is None:
        return EpubMetadata()
    try:
        opf_path = extract_opf_path(container_bytes)
    except etree.XMLSyntaxError:
        return EpubMetadata()
    if not opf_path or opf_path not in archive.files:
        return EpubMetadata()
    return _parse_metadata_from_opf(archive.files[opf_path])


def update_epub_metadata(
    input_path: Path | str,
    output_path: Path | str | None = None,
    *,
    in_place: bool = False,
    title: str | None = None,
    author: str | None = None,
    language: str | None = None,
    publisher: str | None = None,
    date: str | None = None,
    description: str | None = None,
    subjects: Sequence[str] | None = None,
    clear_subjects: bool = False,
    identifier: str | None = None,
    series: str | None = None,
    series_index: str | None = None,
) -> MetadataReport:
    """Update selected metadata fields in an EPUB non-destructively and post-audit.

    Fields left as ``None`` remain completely unchanged. Writes to
    ``<stem>.meta.epub`` by default unless ``output_path`` or ``in_place=True`` is set.
    """
    src = Path(input_path)
    dest = resolve_output_path(
        src,
        Path(output_path) if output_path is not None else None,
        in_place=in_place,
        suffix="meta",
    )

    archive = EpubArchive.from_path(src)
    container_bytes = archive.files.get("META-INF/container.xml")
    opf_path = extract_opf_path(container_bytes) if container_bytes is not None else None

    updated_fields, before, after = apply_metadata_to_archive(
        archive,
        opf_path,
        title=title,
        author=author,
        language=language,
        publisher=publisher,
        date=date,
        description=description,
        subjects=subjects,
        clear_subjects=clear_subjects,
        identifier=identifier,
        series=series,
        series_index=series_index,
    )

    archive.write(dest, strip_os_junk=True)
    audit_after = audit_epub(dest)

    return MetadataReport(
        input_path=str(src),
        output_path=str(dest),
        updated_fields=updated_fields,
        metadata_before=before,
        metadata_after=after,
        audit_after=audit_after,
    )
