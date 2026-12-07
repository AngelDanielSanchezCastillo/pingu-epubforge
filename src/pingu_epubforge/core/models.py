"""Typed data models for EPUB auditing, fixing, and compression reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class Severity(StrEnum):
    """Severity level for an EPUB audit issue."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class TrackingMode(StrEnum):
    """How ``pdf2epub`` renders wide letter-spaced (tracked) text in XHTML."""

    CSS = "css"
    PLAIN = "plain"
    KEEP = "keep"


class TableMode(StrEnum):
    """How ``pdf2epub`` handles detected multi-column grid tables in PDFs."""

    IMAGE = "image"
    TEXT = "text"


class TocPageMode(StrEnum):
    """How HTML Table of Contents pages are handled in the EPUB spine."""

    STANDALONE = "standalone"
    INLINE = "inline"
    NONE = "none"


class LandscapeRotateMode(StrEnum):
    """Optional 90-degree physical rotation for horizontal/landscape interior illustrations."""

    NONE = "none"
    CCW = "ccw"
    CW = "cw"


class ForgePreset(StrEnum):
    """Preconfigured all-in-one profiles for ``forge``."""

    NONE = "none"
    STANDARD = "standard"
    KINDLE = "kindle"
    PINGU = "pingu"


@dataclass(frozen=True)
class Issue:
    """Single structural, encoding, or compatibility issue detected in an EPUB."""

    code: str
    severity: Severity
    message: str
    location: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the issue to a JSON-friendly dictionary."""
        return {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "location": self.location,
        }


@dataclass
class ImageInfo:
    """Metadata and usage statistics for an image inside an EPUB archive."""

    path: str
    media_type: str
    size_bytes: int
    sha256: str
    width: int | None = None
    height: int | None = None
    image_format: str | None = None
    has_transparency: bool = False
    reference_count: int = 0


@dataclass(frozen=True)
class DuplicateImageGroup:
    """Group of identical image payloads (by SHA-256) found inside an EPUB."""

    sha256: str
    paths: list[str]
    copy_count: int
    total_references: int
    width: int | None
    height: int | None
    single_size_bytes: int
    total_size_bytes: int


@dataclass
class MediaSummary:
    """Aggregate archive size, image format breakdown, and duplicate image summary."""

    total_archive_bytes: int = 0
    file_count: int = 0
    image_count: int = 0
    png_count: int = 0
    jpeg_count: int = 0
    other_image_count: int = 0
    total_image_bytes: int = 0
    images: list[ImageInfo] = field(default_factory=list)
    duplicate_groups: list[DuplicateImageGroup] = field(default_factory=list)


@dataclass
class AuditReport:
    """Complete structural and Kindle-compatibility audit report for an EPUB."""

    epub_path: str
    opf_path: str | None = None
    title: str | None = None
    author: str | None = None
    language: str | None = None
    issues: list[Issue] = field(default_factory=list)
    media: MediaSummary = field(default_factory=MediaSummary)

    @property
    def errors(self) -> list[Issue]:
        """Return all critical error issues."""
        return [issue for issue in self.issues if issue.severity is Severity.ERROR]

    @property
    def warnings(self) -> list[Issue]:
        """Return all warning issues."""
        return [issue for issue in self.issues if issue.severity is Severity.WARNING]

    @property
    def infos(self) -> list[Issue]:
        """Return all informational findings."""
        return [issue for issue in self.issues if issue.severity is Severity.INFO]

    @property
    def is_valid(self) -> bool:
        """Return ``True`` when the EPUB has zero critical errors."""
        return len(self.errors) == 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the audit report to a JSON-friendly dictionary."""
        return {
            "epub_path": self.epub_path,
            "opf_path": self.opf_path,
            "title": self.title,
            "author": self.author,
            "language": self.language,
            "is_valid": self.is_valid,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "info_count": len(self.infos),
            "issues": [issue.to_dict() for issue in self.issues],
            "media": asdict(self.media),
        }


@dataclass(frozen=True)
class FixAction:
    """Single deterministic repair action performed by the Kindle fixer."""

    kind: str
    description: str
    source: str | None = None
    target: str | None = None


@dataclass
class FixReport:
    """Summary of structural repairs applied to an EPUB archive."""

    input_path: str
    output_path: str
    actions: list[FixAction]
    audit_before: AuditReport
    audit_after: AuditReport
    toc_page_title: str | None = None
    toc_title_fallback_used: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize the fix report to a JSON-friendly dictionary."""
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "action_count": len(self.actions),
            "actions": [asdict(action) for action in self.actions],
            "errors_before": len(self.audit_before.errors),
            "errors_after": len(self.audit_after.errors),
            "warnings_before": len(self.audit_before.warnings),
            "warnings_after": len(self.audit_after.warnings),
            "toc_page_title": self.toc_page_title,
            "toc_title_fallback_used": self.toc_title_fallback_used,
            "audit_after": self.audit_after.to_dict(),
        }


@dataclass(frozen=True)
class CompressedImageResult:
    """Outcome of optimizing an individual image inside an EPUB."""

    original_path: str
    new_path: str
    original_bytes: int
    new_bytes: int
    converted_to_jpeg: bool
    resized: bool
    skipped_reason: str | None = None


@dataclass
class CompressionReport:
    """Summary of image optimization and target-size packaging for an EPUB."""

    input_path: str
    output_path: str
    original_epub_bytes: int
    final_epub_bytes: int
    quality_used: int
    max_dimension_used: int | None
    target_mb: float | None
    target_met: bool
    converted_count: int
    recompressed_count: int
    skipped_count: int
    results: list[CompressedImageResult]
    audit_after: AuditReport

    @property
    def saved_bytes(self) -> int:
        """Total bytes saved compared to the input archive."""
        return self.original_epub_bytes - self.final_epub_bytes

    @property
    def saved_percent(self) -> float:
        """Percentage of archive size saved (0.0 if input was empty)."""
        if self.original_epub_bytes <= 0:
            return 0.0
        return (self.saved_bytes / self.original_epub_bytes) * 100.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the compression report to a JSON-friendly dictionary."""
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "original_epub_bytes": self.original_epub_bytes,
            "final_epub_bytes": self.final_epub_bytes,
            "saved_bytes": self.saved_bytes,
            "saved_percent": round(self.saved_percent, 2),
            "quality_used": self.quality_used,
            "max_dimension_used": self.max_dimension_used,
            "target_mb": self.target_mb,
            "target_met": self.target_met,
            "converted_count": self.converted_count,
            "recompressed_count": self.recompressed_count,
            "skipped_count": self.skipped_count,
            "results": [asdict(item) for item in self.results],
            "audit_after": self.audit_after.to_dict(),
        }


@dataclass(frozen=True)
class RepeatedImageCandidate:
    """Candidate group of repeated/duplicated images evaluated by the cleaner."""

    sha256: str
    paths: list[str]
    copy_count: int
    total_references: int
    width: int | None
    height: int | None
    single_size_bytes: int
    total_size_bytes: int
    selected: bool
    skip_reason: str | None = None


@dataclass(frozen=True)
class RepeatedTextCandidate:
    """Candidate repeated running header/footer or page-number text pattern."""

    pattern: str
    sample_text: str
    kind: str
    occurrences: int
    files_affected: int
    selected: bool
    skip_reason: str | None = None


@dataclass(frozen=True)
class AnchorMigration:
    """Record of an element ``id`` preserved when removing an empty image wrapper."""

    file_path: str
    anchor_id: str
    strategy: str


@dataclass
class CleanReport:
    """Summary of repeated-image cleanup and anchor preservation for an EPUB."""

    input_path: str
    output_path: str | None
    dry_run: bool
    min_repeats: int
    max_area_ratio: float | None
    candidates: list[RepeatedImageCandidate]
    removed_image_files: list[str]
    removed_img_tags: int
    removed_empty_wrappers: int
    migrated_anchors: list[AnchorMigration]
    cleaned_toc_labels: int
    bytes_removed: int
    audit_after: AuditReport | None = None
    text_candidates: list[RepeatedTextCandidate] = field(default_factory=list)
    removed_text_nodes: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the clean report to a JSON-friendly dictionary."""
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "dry_run": self.dry_run,
            "min_repeats": self.min_repeats,
            "max_area_ratio": self.max_area_ratio,
            "candidate_count": len(self.candidates),
            "selected_candidate_count": sum(1 for c in self.candidates if c.selected),
            "candidates": [asdict(c) for c in self.candidates],
            "text_candidate_count": len(self.text_candidates),
            "selected_text_candidate_count": sum(1 for c in self.text_candidates if c.selected),
            "text_candidates": [asdict(c) for c in self.text_candidates],
            "removed_image_files": list(self.removed_image_files),
            "removed_img_tags": self.removed_img_tags,
            "removed_empty_wrappers": self.removed_empty_wrappers,
            "removed_text_nodes": self.removed_text_nodes,
            "migrated_anchors": [asdict(a) for a in self.migrated_anchors],
            "cleaned_toc_labels": self.cleaned_toc_labels,
            "bytes_removed": self.bytes_removed,
            "audit_after": self.audit_after.to_dict() if self.audit_after is not None else None,
        }


@dataclass
class ForgeReport:
    """Summary of a combined ``forge`` pipeline run (clean -> fix -> compress)."""

    input_path: str
    output_path: str
    original_epub_bytes: int
    final_epub_bytes: int
    clean_report: CleanReport | None
    fix_report: FixReport | None
    compress_report: CompressionReport | None
    audit_after: AuditReport
    preset: str = "none"

    @property
    def saved_bytes(self) -> int:
        """Total bytes saved across all pipeline stages."""
        return self.original_epub_bytes - self.final_epub_bytes

    @property
    def saved_percent(self) -> float:
        """Percentage of archive size saved across all pipeline stages."""
        if self.original_epub_bytes <= 0:
            return 0.0
        return (self.saved_bytes / self.original_epub_bytes) * 100.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the forge report to a JSON-friendly dictionary."""
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "preset": self.preset,
            "original_epub_bytes": self.original_epub_bytes,
            "final_epub_bytes": self.final_epub_bytes,
            "saved_bytes": self.saved_bytes,
            "saved_percent": round(self.saved_percent, 2),
            "clean_report": self.clean_report.to_dict() if self.clean_report is not None else None,
            "fix_report": self.fix_report.to_dict() if self.fix_report is not None else None,
            "compress_report": (
                self.compress_report.to_dict() if self.compress_report is not None else None
            ),
            "audit_after": self.audit_after.to_dict(),
        }


@dataclass
class PdfConvertReport:
    """Summary of a geometric PDF-to-EPUB conversion."""

    input_path: str
    output_path: str
    title: str
    author: str
    language: str
    page_count: int
    chapter_count: int
    paragraph_count: int
    illustrations_kept: int
    images_discarded_repeated: int
    images_discarded_small: int
    output_bytes: int
    audit_after: AuditReport
    has_cover: bool = False
    cover_dimensions: tuple[int, int] | None = None
    cover_source: str = "none"
    has_title_page: bool = False
    toc_page_source: str = "none"
    toc_page_title: str | None = None
    toc_title_fallback_used: bool = False
    inline_toc_blocks_rebuilt: int = 0
    inline_toc_entries_linked: int = 0
    headers_footers_removed: int = 0
    outline_chapters_used: int = 0
    tables_rasterized: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the PDF conversion report to a JSON-friendly dictionary."""
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "title": self.title,
            "author": self.author,
            "language": self.language,
            "page_count": self.page_count,
            "chapter_count": self.chapter_count,
            "paragraph_count": self.paragraph_count,
            "has_cover": self.has_cover,
            "cover_dimensions": list(self.cover_dimensions) if self.cover_dimensions else None,
            "cover_source": self.cover_source,
            "has_title_page": self.has_title_page,
            "toc_page_source": self.toc_page_source,
            "toc_page_title": self.toc_page_title,
            "toc_title_fallback_used": self.toc_title_fallback_used,
            "illustrations_kept": self.illustrations_kept,
            "images_discarded_repeated": self.images_discarded_repeated,
            "images_discarded_small": self.images_discarded_small,
            "headers_footers_removed": self.headers_footers_removed,
            "outline_chapters_used": self.outline_chapters_used,
            "tables_rasterized": self.tables_rasterized,
            "inline_toc_blocks_rebuilt": self.inline_toc_blocks_rebuilt,
            "inline_toc_entries_linked": self.inline_toc_entries_linked,
            "warnings": list(self.warnings),
            "output_bytes": self.output_bytes,
            "audit_after": self.audit_after.to_dict(),
        }


@dataclass
class EpubMetadata:
    """Dublin Core and series metadata extracted from an EPUB ``content.opf``."""

    title: str | None = None
    author: str | None = None
    language: str | None = None
    publisher: str | None = None
    date: str | None = None
    description: str | None = None
    subjects: list[str] = field(default_factory=list)
    identifier: str | None = None
    series: str | None = None
    series_index: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize metadata to a JSON-friendly dictionary."""
        return asdict(self)


@dataclass
class MetadataReport:
    """Result of reading or updating EPUB metadata."""

    input_path: str
    output_path: str | None
    updated_fields: list[str]
    metadata_before: EpubMetadata
    metadata_after: EpubMetadata
    audit_after: AuditReport | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the metadata report to a JSON-friendly dictionary."""
        return {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "updated_fields": list(self.updated_fields),
            "metadata_before": self.metadata_before.to_dict(),
            "metadata_after": self.metadata_after.to_dict(),
            "audit_after": self.audit_after.to_dict() if self.audit_after is not None else None,
        }
