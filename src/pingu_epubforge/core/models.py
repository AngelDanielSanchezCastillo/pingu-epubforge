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
