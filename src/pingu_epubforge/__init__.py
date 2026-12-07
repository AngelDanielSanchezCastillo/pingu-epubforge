"""pingu-epubforge: Tools to inspect, fix, compress, clean, and build EPUB files."""

from pingu_epubforge.__version__ import __version__
from pingu_epubforge.core.models import (
    AnchorMigration,
    AuditReport,
    CleanReport,
    CompressedImageResult,
    CompressionReport,
    DuplicateImageGroup,
    EpubMetadata,
    FixAction,
    FixReport,
    ForgePreset,
    ForgeReport,
    ImageInfo,
    Issue,
    LandscapeRotateMode,
    MediaSummary,
    MetadataReport,
    PdfConvertReport,
    RepeatedImageCandidate,
    RepeatedTextCandidate,
    Severity,
    TableMode,
    TocPageMode,
    TrackingMode,
)
from pingu_epubforge.tools.auditor import audit_epub
from pingu_epubforge.tools.cleaner import clean_epub
from pingu_epubforge.tools.compressor import compress_epub
from pingu_epubforge.tools.forge import forge_epub
from pingu_epubforge.tools.kindle_fixer import fix_epub
from pingu_epubforge.tools.metadata import read_epub_metadata, update_epub_metadata
from pingu_epubforge.tools.pdf_converter import pdf_to_epub

__all__ = [
    "AnchorMigration",
    "AuditReport",
    "CleanReport",
    "CompressedImageResult",
    "CompressionReport",
    "DuplicateImageGroup",
    "EpubMetadata",
    "FixAction",
    "FixReport",
    "ForgePreset",
    "ForgeReport",
    "ImageInfo",
    "Issue",
    "LandscapeRotateMode",
    "MediaSummary",
    "MetadataReport",
    "PdfConvertReport",
    "RepeatedImageCandidate",
    "RepeatedTextCandidate",
    "Severity",
    "TableMode",
    "TocPageMode",
    "TrackingMode",
    "__version__",
    "audit_epub",
    "clean_epub",
    "compress_epub",
    "fix_epub",
    "forge_epub",
    "pdf_to_epub",
    "read_epub_metadata",
    "update_epub_metadata",
]
