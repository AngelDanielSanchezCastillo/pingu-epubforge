"""XML, XHTML, OPF, NCX, and NAV parsing and path resolution utilities."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote

from lxml import etree

CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
NCX_NS = "http://www.daisy.org/z3986/2005/ncx/"
XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"
XLINK_NS = "http://www.w3.org/1999/xlink"

_URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

_XML_DECL_RE = re.compile(
    rb"^(?:\xef\xbb\xbf)?\s*<\?xml\b([^?]*)\?>",
    re.IGNORECASE | re.DOTALL,
)
_ENCODING_ATTR_RE = re.compile(
    rb"""encoding\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_TOC_DOT_LEADER_RE = re.compile(
    r"\s*(?:\.{2,}|(?:\.\s+){2,}\.?|…+|·{2,})\s*(?:[0-9]+|[ivxlcdm]+)?\s*$",
    re.IGNORECASE,
)

_XHTML_MEDIA_TYPES = frozenset(
    {
        "application/xhtml+xml",
        "text/html",
        "application/x-dtbook+xml",
    }
)
_XHTML_EXTENSIONS = frozenset({".xhtml", ".html", ".htm", ".xml"})
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"})


@dataclass(frozen=True)
class ManifestItem:
    """Single ``<item>`` entry parsed from ``content.opf``."""

    id: str
    href: str
    full_path: str
    media_type: str
    properties: str | None = None


@dataclass(frozen=True)
class OpfData:
    """Parsed metadata, manifest, and spine extracted from an OPF package document."""

    opf_path: str
    opf_dir: str
    title: str | None
    author: str | None
    language: str | None
    manifest: list[ManifestItem]
    manifest_by_id: dict[str, ManifestItem]
    spine_idrefs: list[str]
    toc_id: str | None
    version: str = "2.0"
    has_dcterms_modified: bool = False


def _strict_parser() -> etree.XMLParser:
    """Create a hardened XML parser disabling entity resolution and network access."""
    return etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


def _lenient_parser() -> etree.XMLParser:
    """Create a recovering XML parser for extracting references from imperfect XHTML."""
    return etree.XMLParser(resolve_entities=False, no_network=True, recover=True, huge_tree=False)


def parse_xml(data: bytes) -> etree._Element:
    """Parse XML bytes strictly using a hardened lxml parser."""
    return etree.fromstring(data, parser=_strict_parser())


def parse_xml_lenient(data: bytes) -> etree._Element | None:
    """Parse XML/XHTML bytes with recovery enabled, returning ``None`` on total failure."""
    try:
        return etree.fromstring(data, parser=_lenient_parser())
    except etree.XMLSyntaxError:
        return None


def local_name(tag: object) -> str:
    """Return the XML local tag name without namespace braces."""
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def is_external_href(href: str) -> bool:
    """Return ``True`` if ``href`` uses a URI scheme or protocol-relative URL."""
    stripped = href.strip()
    if not stripped:
        return False
    return stripped.startswith("//") or bool(_URI_SCHEME_RE.match(stripped))


def resolve_epub_path(base_file: str, href: str) -> tuple[str, str | None]:
    """Resolve an EPUB-internal relative ``href`` against ``base_file``.

    Returns:
        A tuple ``(normalized_posix_path, fragment)`` where ``fragment`` is the
        anchor ID without ``#`` (or ``None``). If ``href`` starts with ``#``,
        the target path is ``base_file``.
    """
    raw = href.strip()
    if "#" in raw:
        path_part, fragment_raw = raw.split("#", 1)
        fragment: str | None = unquote(fragment_raw) if fragment_raw else None
    else:
        path_part = raw
        fragment = None

    decoded_path = unquote(path_part)
    if not decoded_path:
        return base_file, fragment

    base_dir = posixpath.dirname(base_file)
    joined = posixpath.join(base_dir, decoded_path) if base_dir else decoded_path
    normalized = posixpath.normpath(joined).lstrip("/")
    return normalized, fragment


def make_relative_href(from_file: str, to_file: str, fragment: str | None = None) -> str:
    """Compute a POSIX relative href from ``from_file`` to ``to_file``."""
    from_dir = posixpath.dirname(from_file)
    rel = posixpath.relpath(to_file, from_dir) if from_dir else to_file
    rel = rel.replace("\\", "/")
    encoded = quote(rel, safe="/:@!$&'()*+,;=-._~")
    if fragment:
        return f"{encoded}#{quote(fragment, safe=':@!$&()*+,;=-._~')}"
    return encoded


def has_utf8_xml_declaration(data: bytes) -> bool:
    """Return ``True`` if ``data`` begins with an XML declaration specifying UTF-8."""
    match = _XML_DECL_RE.match(data)
    if match is None:
        return False
    attrs = match.group(1)
    enc_match = _ENCODING_ATTR_RE.search(attrs)
    if enc_match is None:
        return False
    return enc_match.group(1).strip().lower() in {b"utf-8", b"utf8"}


def ensure_utf8_xml_declaration(data: bytes) -> tuple[bytes, bool]:
    """Ensure ``data`` starts with ``<?xml version="1.0" encoding="utf-8"?>``.

    Returns:
        Tuple ``(updated_bytes, changed)``.
    """
    raw = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    decl = b'<?xml version="1.0" encoding="utf-8"?>'

    match = _XML_DECL_RE.match(raw)
    if match is not None:
        attrs = match.group(1)
        enc_match = _ENCODING_ATTR_RE.search(attrs)
        if enc_match is not None and enc_match.group(1).strip().lower() in {b"utf-8", b"utf8"}:
            return raw, raw != data
        # Replace existing XML declaration with canonical UTF-8 declaration.
        remainder = raw[match.end() :]
        return decl + remainder, True

    return decl + b"\n" + raw.lstrip(b"\r\n"), True


def extract_opf_path(container_xml: bytes) -> str | None:
    """Extract the OPF ``full-path`` from ``META-INF/container.xml``."""
    root = parse_xml(container_xml)
    for elem in root.iter():
        if local_name(elem.tag) == "rootfile":
            full_path = elem.get("full-path")
            if full_path:
                return unquote(full_path.strip()).lstrip("/")
    return None


def parse_opf(opf_path: str, opf_bytes: bytes) -> OpfData:
    """Parse ``content.opf`` into a structured :class:`OpfData` instance."""
    root = parse_xml(opf_bytes)
    opf_dir = posixpath.dirname(opf_path)

    version = (root.get("version") or "2.0").strip()
    has_dcterms_modified = False
    title: str | None = None
    author: str | None = None
    language: str | None = None
    manifest: list[ManifestItem] = []
    manifest_by_id: dict[str, ManifestItem] = {}
    spine_idrefs: list[str] = []
    toc_id: str | None = None

    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag == "title" and title is None and elem.text:
            title = elem.text.strip()
        elif tag == "creator" and author is None and elem.text:
            author = elem.text.strip()
        elif tag == "language" and language is None and elem.text:
            language = elem.text.strip()
        elif (
            tag == "meta"
            and (elem.get("property") or "").strip() == "dcterms:modified"
            and (elem.text or "").strip()
        ):
            has_dcterms_modified = True
        elif tag == "item":
            item_id = elem.get("id", "").strip()
            href = elem.get("href", "").strip()
            media_type = elem.get("media-type", "").strip()
            properties = elem.get("properties")
            if item_id and href:
                full_path, _ = resolve_epub_path(opf_path, href)
                item = ManifestItem(
                    id=item_id,
                    href=href,
                    full_path=full_path,
                    media_type=media_type,
                    properties=properties,
                )
                manifest.append(item)
                manifest_by_id[item_id] = item
        elif tag == "spine":
            toc_id = elem.get("toc")
        elif tag == "itemref":
            idref = elem.get("idref", "").strip()
            if idref:
                spine_idrefs.append(idref)

    return OpfData(
        opf_path=opf_path,
        opf_dir=opf_dir,
        title=title,
        author=author,
        language=language,
        manifest=manifest,
        manifest_by_id=manifest_by_id,
        spine_idrefs=spine_idrefs,
        toc_id=toc_id,
        version=version,
        has_dcterms_modified=has_dcterms_modified,
    )


def extract_element_ids(xml_bytes: bytes) -> set[str]:
    """Extract every ``id`` attribute value from an XHTML/HTML document."""
    root = parse_xml_lenient(xml_bytes)
    if root is None:
        return set()
    ids: set[str] = set()
    for elem in root.iter():
        elem_id = elem.get("id")
        if elem_id:
            ids.add(elem_id)
    return ids


def is_xhtml_media_type(media_type: str, path: str = "") -> bool:
    """Return ``True`` if the manifest media type or extension represents XHTML/HTML."""
    if media_type.lower() in _XHTML_MEDIA_TYPES:
        return True
    ext = posixpath.splitext(path.lower())[1]
    return ext in {".xhtml", ".html", ".htm"}


def is_image_media_type(media_type: str, path: str = "") -> bool:
    """Return ``True`` if the manifest media type or extension represents an image."""
    if media_type.lower().startswith("image/"):
        return True
    ext = posixpath.splitext(path.lower())[1]
    return ext in _IMAGE_EXTENSIONS


def serialize_xml_utf8(root: etree._Element) -> bytes:
    """Serialize an lxml element with a canonical double-quoted UTF-8 XML declaration."""
    body = etree.tostring(root, encoding="utf-8", xml_declaration=False)
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + body + b"\n"


def clean_toc_label(text: str) -> str:
    """Strip trailing printed-PDF dot leaders and page numbers from a TOC label."""
    cleaned = _TOC_DOT_LEADER_RE.sub("", text).strip()
    return cleaned if cleaned else text.strip()
