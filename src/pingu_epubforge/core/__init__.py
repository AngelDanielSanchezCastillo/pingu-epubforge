"""Core EPUB I/O, data models, and XML utilities."""

from pingu_epubforge.core.epub_io import (
    EPUB_MIMETYPE_BYTES,
    EpubArchive,
    ZipEntryMeta,
    extract_epub,
    is_os_junk,
    resolve_output_path,
)
from pingu_epubforge.core.models import (
    AuditReport,
    CompressedImageResult,
    CompressionReport,
    DuplicateImageGroup,
    FixAction,
    FixReport,
    ImageInfo,
    Issue,
    MediaSummary,
    Severity,
)

__all__ = [
    "AuditReport",
    "CompressedImageResult",
    "CompressionReport",
    "DuplicateImageGroup",
    "EPUB_MIMETYPE_BYTES",
    "EpubArchive",
    "FixAction",
    "FixReport",
    "ImageInfo",
    "Issue",
    "MediaSummary",
    "Severity",
    "ZipEntryMeta",
    "extract_epub",
    "is_os_junk",
    "resolve_output_path",
]
