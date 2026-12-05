"""Structural, navigation, encoding, and Kindle-compatibility auditor for EPUB files."""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import unicodedata
import zipfile
from collections import defaultdict
from pathlib import Path

from lxml import etree
from PIL import Image, UnidentifiedImageError

from pingu_epubforge.core.epub_io import EPUB_MIMETYPE_BYTES, EpubArchive, is_os_junk
from pingu_epubforge.core.models import (
    AuditReport,
    DuplicateImageGroup,
    ImageInfo,
    Issue,
    MediaSummary,
    Severity,
)
from pingu_epubforge.core.xml_utils import (
    XLINK_NS,
    OpfData,
    extract_element_ids,
    extract_opf_path,
    has_utf8_xml_declaration,
    is_external_href,
    is_image_media_type,
    is_xhtml_media_type,
    local_name,
    parse_opf,
    parse_xml,
    parse_xml_lenient,
    resolve_epub_path,
)

_FOOTNOTE_PREFIXES = ("back_note", "backnote", "fn", "ftn", "note", "footnote")
_EMAIL_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _image_has_real_transparency(image: Image.Image) -> bool:
    """Return ``True`` only if an image actually uses non-opaque transparency."""
    if image.mode in {"RGBA", "LA"}:
        alpha = image.getchannel("A")
        extrema = alpha.getextrema()
        if isinstance(extrema, tuple) and len(extrema) == 2 and isinstance(extrema[0], int | float):
            return extrema[0] < 255
        return False
    if image.mode == "P" and "transparency" in image.info:
        rgba = image.convert("RGBA")
        alpha = rgba.getchannel("A")
        extrema = alpha.getextrema()
        if isinstance(extrema, tuple) and len(extrema) == 2 and isinstance(extrema[0], int | float):
            return extrema[0] < 255
    return False


def _audit_container(archive: EpubArchive, issues: list[Issue]) -> None:
    """Validate ZIP container ordering, mimetype storage, and OS junk artifacts."""
    if not archive.entries_meta:
        issues.append(
            Issue(
                code="ARCHIVE_EMPTY",
                severity=Severity.ERROR,
                message="EPUB ZIP archive contains no entries.",
            )
        )
        return

    first = archive.entries_meta[0]
    if "mimetype" not in archive.files:
        issues.append(
            Issue(
                code="MIMETYPE_MISSING",
                severity=Severity.ERROR,
                message="Missing required 'mimetype' file in EPUB container.",
            )
        )
    else:
        if first.filename != "mimetype":
            issues.append(
                Issue(
                    code="MIMETYPE_NOT_FIRST",
                    severity=Severity.ERROR,
                    message=(
                        f"'mimetype' must be the first ZIP entry (found '{first.filename}' first)."
                    ),
                    location="mimetype",
                )
            )
        mime_meta = next((m for m in archive.entries_meta if m.filename == "mimetype"), None)
        if mime_meta is not None and mime_meta.compress_type != zipfile.ZIP_STORED:
            issues.append(
                Issue(
                    code="MIMETYPE_COMPRESSED",
                    severity=Severity.ERROR,
                    message="'mimetype' must be stored uncompressed (ZIP_STORED).",
                    location="mimetype",
                )
            )
        if archive.files["mimetype"] != EPUB_MIMETYPE_BYTES:
            issues.append(
                Issue(
                    code="MIMETYPE_INVALID_CONTENT",
                    severity=Severity.ERROR,
                    message=(
                        "'mimetype' must contain exact bytes 'application/epub+zip' "
                        "without trailing whitespace or newline."
                    ),
                    location="mimetype",
                )
            )

    for member in archive.files:
        if is_os_junk(member):
            issues.append(
                Issue(
                    code="OS_JUNK_FILE",
                    severity=Severity.WARNING,
                    message=f"OS metadata junk file found inside EPUB: '{member}'.",
                    location=member,
                )
            )
        if not member.isascii():
            issues.append(
                Issue(
                    code="NON_ASCII_FILENAME",
                    severity=Severity.WARNING,
                    message=(
                        f"Non-ASCII filename '{member}' can trigger Kindle E999 or "
                        "cross-platform encoding failures."
                    ),
                    location=member,
                )
            )


def _find_opf(archive: EpubArchive, issues: list[Issue]) -> tuple[str | None, OpfData | None]:
    """Validate META-INF/container.xml and parse the referenced OPF package document."""
    container_bytes = archive.files.get("META-INF/container.xml")
    if container_bytes is None:
        issues.append(
            Issue(
                code="CONTAINER_MISSING",
                severity=Severity.ERROR,
                message="Missing required 'META-INF/container.xml'.",
                location="META-INF/container.xml",
            )
        )
        return None, None

    try:
        opf_path = extract_opf_path(container_bytes)
    except etree.XMLSyntaxError as exc:
        issues.append(
            Issue(
                code="CONTAINER_INVALID",
                severity=Severity.ERROR,
                message=f"Malformed 'META-INF/container.xml': {exc}",
                location="META-INF/container.xml",
            )
        )
        return None, None

    if not opf_path:
        issues.append(
            Issue(
                code="CONTAINER_NO_ROOTFILE",
                severity=Severity.ERROR,
                message="'META-INF/container.xml' does not declare a rootfile full-path.",
                location="META-INF/container.xml",
            )
        )
        return None, None

    opf_bytes = archive.files.get(opf_path)
    if opf_bytes is None:
        issues.append(
            Issue(
                code="OPF_MISSING",
                severity=Severity.ERROR,
                message=(
                    f"OPF package document '{opf_path}' referenced by container.xml is missing."
                ),
                location=opf_path,
            )
        )
        return opf_path, None

    try:
        opf_data = parse_opf(opf_path, opf_bytes)
    except etree.XMLSyntaxError as exc:
        issues.append(
            Issue(
                code="OPF_INVALID",
                severity=Severity.ERROR,
                message=f"Malformed OPF document '{opf_path}': {exc}",
                location=opf_path,
            )
        )
        return opf_path, None

    return opf_path, opf_data


def _build_nfc_index(files: dict[str, bytes]) -> dict[str, list[str]]:
    """Map NFC-normalized ZIP member names to exact member names."""
    index: dict[str, list[str]] = defaultdict(list)
    for member in files:
        index[unicodedata.normalize("NFC", member)].append(member)
    return index


def _resolve_existing_member(
    target_path: str,
    files: dict[str, bytes],
    nfc_index: dict[str, list[str]],
) -> tuple[str | None, bool]:
    """Look up ``target_path`` in ``files``, detecting Unicode NFC/NFD mismatches.

    Returns:
        ``(actual_member_path, unicode_mismatch)``.
    """
    if target_path in files:
        return target_path, False
    nfc_target = unicodedata.normalize("NFC", target_path)
    matches = nfc_index.get(nfc_target, [])
    if len(matches) == 1:
        return matches[0], True
    return None, False


def _audit_navigation_doc(
    doc_path: str,
    doc_bytes: bytes,
    *,
    is_ncx: bool,
    archive: EpubArchive,
    nfc_index: dict[str, list[str]],
    ids_by_file: dict[str, set[str]],
    issues: list[Issue],
) -> None:
    """Validate targets inside ``toc.ncx`` or EPUB 3 ``nav.xhtml``."""
    try:
        root = parse_xml(doc_bytes)
    except etree.XMLSyntaxError as exc:
        issues.append(
            Issue(
                code="XML_MALFORMED",
                severity=Severity.ERROR,
                message=f"Malformed navigation XML '{doc_path}': {exc}",
                location=doc_path,
            )
        )
        return

    code_missing_file = "NCX_MISSING_FILE" if is_ncx else "NAV_MISSING_FILE"
    code_missing_anchor = "NCX_MISSING_ANCHOR" if is_ncx else "NAV_MISSING_ANCHOR"

    for elem in root.iter():
        tag = local_name(elem.tag)
        if is_ncx and tag == "content":
            href = elem.get("src", "").strip()
        elif not is_ncx and tag == "a":
            href = elem.get("href", "").strip()
        else:
            continue

        if not href or is_external_href(href):
            continue

        target_path, fragment = resolve_epub_path(doc_path, href)
        actual_member, _ = _resolve_existing_member(target_path, archive.files, nfc_index)
        if actual_member is None:
            issues.append(
                Issue(
                    code=code_missing_file,
                    severity=Severity.ERROR,
                    message=f"Navigation target '{href}' resolves to missing file '{target_path}'.",
                    location=doc_path,
                )
            )
            continue

        if fragment:
            doc_ids = ids_by_file.get(actual_member, set())
            if fragment not in doc_ids:
                issues.append(
                    Issue(
                        code=code_missing_anchor,
                        severity=Severity.ERROR,
                        message=(
                            f"Navigation target '{href}' references missing anchor "
                            f"'#{fragment}' in '{actual_member}'."
                        ),
                        location=doc_path,
                    )
                )


def _build_media_summary(
    archive: EpubArchive,
    opf_data: OpfData | None,
    image_refs: dict[str, int],
) -> MediaSummary:
    """Compute archive size, image format breakdown, and SHA-256 duplicate groups."""
    media_type_by_path: dict[str, str] = {}
    if opf_data is not None:
        for item in opf_data.manifest:
            media_type_by_path[item.full_path] = item.media_type

    images: list[ImageInfo] = []
    png_count = 0
    jpeg_count = 0
    other_count = 0
    total_image_bytes = 0

    for member, payload in archive.files.items():
        if is_os_junk(member):
            continue
        mtype = media_type_by_path.get(member, "")
        if not is_image_media_type(mtype, member):
            continue

        sha256 = hashlib.sha256(payload).hexdigest()
        size_bytes = len(payload)
        total_image_bytes += size_bytes

        width: int | None = None
        height: int | None = None
        img_format: str | None = None
        has_transparency = False

        ext = posixpath.splitext(member.lower())[1]
        if mtype.lower() == "image/svg+xml" or ext == ".svg":
            img_format = "SVG"
            other_count += 1
        else:
            try:
                with Image.open(io.BytesIO(payload)) as pil_img:
                    width, height = pil_img.size
                    img_format = pil_img.format
                    has_transparency = _image_has_real_transparency(pil_img)
            except (UnidentifiedImageError, OSError):
                img_format = None

            fmt_upper = (img_format or "").upper()
            if fmt_upper == "PNG" or mtype.lower() == "image/png" or ext == ".png":
                png_count += 1
            elif (
                fmt_upper in {"JPEG", "JPG"}
                or mtype.lower() in {"image/jpeg", "image/jpg"}
                or ext in {".jpg", ".jpeg"}
            ):
                jpeg_count += 1
            else:
                other_count += 1

        images.append(
            ImageInfo(
                path=member,
                media_type=mtype or f"image/{(img_format or 'unknown').lower()}",
                size_bytes=size_bytes,
                sha256=sha256,
                width=width,
                height=height,
                image_format=img_format,
                has_transparency=has_transparency,
                reference_count=image_refs.get(member, 0),
            )
        )

    by_hash: dict[str, list[ImageInfo]] = defaultdict(list)
    for img in images:
        by_hash[img.sha256].append(img)

    duplicate_groups: list[DuplicateImageGroup] = []
    for digest, group in by_hash.items():
        total_refs = sum(item.reference_count for item in group)
        if len(group) > 1 or total_refs > 1:
            first = group[0]
            duplicate_groups.append(
                DuplicateImageGroup(
                    sha256=digest,
                    paths=[item.path for item in group],
                    copy_count=len(group),
                    total_references=total_refs,
                    width=first.width,
                    height=first.height,
                    single_size_bytes=first.size_bytes,
                    total_size_bytes=sum(item.size_bytes for item in group),
                )
            )
    duplicate_groups.sort(key=lambda g: g.total_size_bytes, reverse=True)

    return MediaSummary(
        total_archive_bytes=archive.archive_size_bytes,
        file_count=len(archive.files),
        image_count=len(images),
        png_count=png_count,
        jpeg_count=jpeg_count,
        other_image_count=other_count,
        total_image_bytes=total_image_bytes,
        images=images,
        duplicate_groups=duplicate_groups,
    )


def audit_epub(epub_path: Path | str) -> AuditReport:
    """Run a comprehensive structural and Kindle-compatibility audit on an EPUB.

    Args:
        epub_path: Path to the ``.epub`` file to inspect.

    Returns:
        An :class:`AuditReport` containing all detected issues and media metrics.
    """
    path = Path(epub_path)
    issues: list[Issue] = []

    try:
        archive = EpubArchive.from_path(path)
    except zipfile.BadZipFile as exc:
        return AuditReport(
            epub_path=str(path),
            issues=[
                Issue(
                    code="INVALID_ZIP",
                    severity=Severity.ERROR,
                    message=f"File is not a valid ZIP/EPUB archive: {exc}",
                )
            ],
        )

    _audit_container(archive, issues)
    opf_path, opf_data = _find_opf(archive, issues)

    nfc_index = _build_nfc_index(archive.files)
    image_refs: dict[str, int] = defaultdict(int)

    if opf_data is None:
        media = _build_media_summary(archive, None, image_refs)
        return AuditReport(
            epub_path=str(path),
            opf_path=opf_path,
            issues=issues,
            media=media,
        )

    # 1. Manifest checks (exact existence, Unicode NFC/NFD mismatch, EPUB 2/3 schema rules)
    manifested_actual_paths: set[str] = set()
    xhtml_members: list[str] = []
    manifest_item_by_actual: dict[str, str | None] = {}
    is_epub2 = opf_data.version.startswith("2")
    is_epub3 = opf_data.version.startswith("3")

    if opf_data.author and _EMAIL_ADDRESS_RE.match(opf_data.author.strip()):
        issues.append(
            Issue(
                code="CREATOR_EMAIL_ADDRESS",
                severity=Severity.WARNING,
                message=(
                    f"<dc:creator> looks like a raw email address ('{opf_data.author}'), "
                    "which can cause Amazon Send to Kindle to filter or reject the EPUB."
                ),
                location=opf_data.opf_path,
            )
        )

    if is_epub3 and not opf_data.has_dcterms_modified:
        issues.append(
            Issue(
                code="EPUB3_MISSING_MODIFIED",
                severity=Severity.WARNING,
                message=(
                    "EPUB 3 package is missing required "
                    '<meta property="dcterms:modified"> timestamp.'
                ),
                location=opf_data.opf_path,
            )
        )

    for item in opf_data.manifest:
        if is_epub2 and item.properties:
            issues.append(
                Issue(
                    code="EPUB2_INVALID_PROPERTIES",
                    severity=Severity.ERROR,
                    message=(
                        f"OPF 2.0 manifest item '{item.id}' uses EPUB 3-only attribute "
                        f'properties="{item.properties}" (rejected by Send to Kindle / EPUBCheck).'
                    ),
                    location=opf_data.opf_path,
                )
            )
        actual_member, unicode_mismatch = _resolve_existing_member(
            item.full_path, archive.files, nfc_index
        )
        if actual_member is None:
            issues.append(
                Issue(
                    code="MANIFEST_MISSING_FILE",
                    severity=Severity.ERROR,
                    message=(
                        f"Manifest item '{item.id}' ('{item.href}') not found at "
                        f"'{item.full_path}' inside ZIP."
                    ),
                    location=opf_data.opf_path,
                )
            )
            continue

        manifested_actual_paths.add(actual_member)
        manifest_item_by_actual[actual_member] = item.properties
        if unicode_mismatch:
            issues.append(
                Issue(
                    code="UNICODE_NFD_MISMATCH",
                    severity=Severity.ERROR,
                    message=(
                        f"Unicode normalization mismatch for manifest item '{item.id}': "
                        f"OPF references '{item.full_path}' but ZIP stores '{actual_member}' "
                        "(Kindle E999 root cause)."
                    ),
                    location=opf_data.opf_path,
                )
            )

        if is_xhtml_media_type(item.media_type, actual_member):
            xhtml_members.append(actual_member)

    # 2. Spine integrity
    for idref in opf_data.spine_idrefs:
        if idref not in opf_data.manifest_by_id:
            issues.append(
                Issue(
                    code="SPINE_MISSING_MANIFEST",
                    severity=Severity.ERROR,
                    message=f"Spine idref '{idref}' does not match any manifest item.",
                    location=opf_data.opf_path,
                )
            )

    # 3. Unmanifested orphan files
    for member in archive.files:
        if (
            member == "mimetype"
            or member == opf_data.opf_path
            or member.startswith("META-INF/")
            or is_os_junk(member)
        ):
            continue
        if member not in manifested_actual_paths:
            issues.append(
                Issue(
                    code="ORPHAN_FILE",
                    severity=Severity.WARNING,
                    message=f"File '{member}' exists in the ZIP archive but is not in manifest.",
                    location=member,
                )
            )

    # 4. Pre-index all element IDs across XHTML files + check XML well-formedness & UTF-8 decl
    ids_by_file: dict[str, set[str]] = {}
    id_locations: dict[str, list[str]] = defaultdict(list)

    for member in xhtml_members:
        payload = archive.files[member]
        if not has_utf8_xml_declaration(payload):
            issues.append(
                Issue(
                    code="MISSING_XML_UTF8_DECL",
                    severity=Severity.WARNING,
                    message=(
                        f"Missing explicit UTF-8 XML declaration in '{member}' "
                        "(may cause mojibake in Send to Kindle)."
                    ),
                    location=member,
                )
            )
        try:
            parse_xml(payload)
        except etree.XMLSyntaxError as exc:
            issues.append(
                Issue(
                    code="XML_MALFORMED",
                    severity=Severity.ERROR,
                    message=f"Malformed XHTML/XML in '{member}': {exc}",
                    location=member,
                )
            )
        if is_epub3:
            item_props = (manifest_item_by_actual.get(member) or "").split()
            if b"<svg" in payload.lower() and "svg" not in item_props:
                issues.append(
                    Issue(
                        code="EPUB3_MISSING_SVG_PROPERTY",
                        severity=Severity.WARNING,
                        message=(
                            f"EPUB 3 XHTML document '{member}' contains inline <svg> "
                            'without properties="svg" in the OPF manifest.'
                        ),
                        location=opf_data.opf_path,
                    )
                )
        doc_ids = extract_element_ids(payload)
        ids_by_file[member] = doc_ids
        for elem_id in doc_ids:
            id_locations[elem_id].append(member)

    # 5. Validate internal <img> and <a> references across XHTML documents
    for member in xhtml_members:
        root = parse_xml_lenient(archive.files[member])
        if root is None:
            continue

        for elem in root.iter():
            tag = local_name(elem.tag)
            if tag == "img":
                src = elem.get("src", "").strip()
                if not src or is_external_href(src):
                    continue
                target_path, _ = resolve_epub_path(member, src)
                actual_img, _ = _resolve_existing_member(target_path, archive.files, nfc_index)
                if actual_img is None:
                    issues.append(
                        Issue(
                            code="BROKEN_IMG_REF",
                            severity=Severity.ERROR,
                            message=(
                                f"Broken image reference '{src}' in '{member}' "
                                f"(resolved to '{target_path}')."
                            ),
                            location=member,
                        )
                    )
                else:
                    image_refs[actual_img] += 1

            elif tag == "image":
                src = (elem.get(f"{{{XLINK_NS}}}href") or elem.get("href") or "").strip()
                if not src or is_external_href(src):
                    continue
                target_path, _ = resolve_epub_path(member, src)
                actual_img, _ = _resolve_existing_member(target_path, archive.files, nfc_index)
                if actual_img is None:
                    issues.append(
                        Issue(
                            code="BROKEN_IMG_REF",
                            severity=Severity.ERROR,
                            message=(
                                f"Broken SVG image reference '{src}' in '{member}' "
                                f"(resolved to '{target_path}')."
                            ),
                            location=member,
                        )
                    )
                else:
                    image_refs[actual_img] += 1

            elif tag == "a":
                href = elem.get("href", "").strip()
                if not href or is_external_href(href):
                    continue
                target_path, fragment = resolve_epub_path(member, href)
                actual_target, _ = _resolve_existing_member(target_path, archive.files, nfc_index)

                is_footnote_like = bool(
                    fragment and fragment.lower().startswith(_FOOTNOTE_PREFIXES)
                )

                if actual_target is None:
                    code = (
                        "BROKEN_FOOTNOTE_BACKLINK"
                        if is_footnote_like and fragment and fragment in id_locations
                        else "BROKEN_LINK_REF"
                    )
                    hint = ""
                    if fragment and fragment in id_locations:
                        hint = f" (anchor '#{fragment}' exists in {id_locations[fragment][0]})"
                    issues.append(
                        Issue(
                            code=code,
                            severity=Severity.ERROR,
                            message=(
                                f"Broken internal link '{href}' in '{member}' "
                                f"(missing target '{target_path}'){hint}."
                            ),
                            location=member,
                        )
                    )
                elif (
                    fragment
                    and actual_target in ids_by_file
                    and fragment not in ids_by_file[actual_target]
                ):
                    code = "BROKEN_FOOTNOTE_BACKLINK" if is_footnote_like else "BROKEN_LINK_ANCHOR"
                    hint = ""
                    if fragment in id_locations:
                        hint = f" (anchor '#{fragment}' exists in {id_locations[fragment][0]})"
                    issues.append(
                        Issue(
                            code=code,
                            severity=Severity.ERROR,
                            message=(
                                f"Broken anchor '#{fragment}' in link '{href}' from "
                                f"'{member}'{hint}."
                            ),
                            location=member,
                        )
                    )

    # 6. Validate NCX and EPUB 3 NAV documents
    ncx_item = opf_data.manifest_by_id.get(opf_data.toc_id) if opf_data.toc_id else None
    if ncx_item is None:
        ncx_item = next(
            (i for i in opf_data.manifest if i.media_type == "application/x-dtbncx+xml"),
            None,
        )
    if ncx_item is not None:
        actual_ncx, _ = _resolve_existing_member(ncx_item.full_path, archive.files, nfc_index)
        if actual_ncx is not None:
            _audit_navigation_doc(
                actual_ncx,
                archive.files[actual_ncx],
                is_ncx=True,
                archive=archive,
                nfc_index=nfc_index,
                ids_by_file=ids_by_file,
                issues=issues,
            )

    for item in opf_data.manifest:
        props = (item.properties or "").split()
        if "nav" in props:
            actual_nav, _ = _resolve_existing_member(item.full_path, archive.files, nfc_index)
            if actual_nav is not None:
                _audit_navigation_doc(
                    actual_nav,
                    archive.files[actual_nav],
                    is_ncx=False,
                    archive=archive,
                    nfc_index=nfc_index,
                    ids_by_file=ids_by_file,
                    issues=issues,
                )

    media = _build_media_summary(archive, opf_data, image_refs)
    return AuditReport(
        epub_path=str(path),
        opf_path=opf_data.opf_path,
        title=opf_data.title,
        author=opf_data.author,
        language=opf_data.language,
        issues=issues,
        media=media,
    )
