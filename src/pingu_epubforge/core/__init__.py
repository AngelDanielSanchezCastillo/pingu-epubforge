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
    AnchorMigration,
    AuditReport,
    CleanReport,
    CompressedImageResult,
    CompressionReport,
    DuplicateImageGroup,
    FixAction,
    FixReport,
    ForgeReport,
    ImageInfo,
    Issue,
    MediaSummary,
    RepeatedImageCandidate,
    Severity,
)

__all__ = [
    "AnchorMigration",
    "AuditReport",
    "CleanReport",
    "CompressedImageResult",
    "CompressionReport",
    "DuplicateImageGroup",
    "EPUB_MIMETYPE_BYTES",
    "EpubArchive",
    "FixAction",
    "FixReport",
    "ForgeReport",
    "ImageInfo",
    "Issue",
    "MediaSummary",
    "RepeatedImageCandidate",
    "Severity",
    "ZipEntryMeta",
    "extract_epub",
    "is_os_junk",
    "resolve_output_path",
]
