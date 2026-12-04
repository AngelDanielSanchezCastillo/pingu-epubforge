"""Safe EPUB container I/O, extraction, and standards-compliant ZIP packaging."""

from __future__ import annotations

import io
import os
import posixpath
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

EPUB_MIMETYPE_BYTES = b"application/epub+zip"

_OS_JUNK_BASENAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})


def is_os_junk(member_path: str) -> bool:
    """Return ``True`` if a ZIP member path is OS metadata junk.

    Matches macOS ``.DS_Store``, ``__MACOSX/`` trees, AppleDouble ``._*`` files,
    and Windows ``Thumbs.db`` / ``desktop.ini`` artifacts.
    """
    normalized = member_path.replace("\\", "/").strip("/")
    if not normalized:
        return False
    parts = normalized.split("/")
    if any(part == "__MACOSX" for part in parts):
        return True
    basename = parts[-1]
    return basename in _OS_JUNK_BASENAMES or basename.startswith("._")


def resolve_output_path(
    input_path: Path,
    output_path: Path | None = None,
    *,
    in_place: bool = False,
    suffix: str = "fixed",
) -> Path:
    """Determine the destination EPUB path following non-destructive defaults.

    Args:
        input_path: Source EPUB file path.
        output_path: Explicit output path if provided by the user.
        in_place: When ``True``, overwrite ``input_path`` atomically.
        suffix: Suffix inserted before the extension when generating a default
            output filename (for example ``book.fixed.epub``).

    Raises:
        ValueError: If both ``output_path`` and ``in_place=True`` are provided.
    """
    if in_place and output_path is not None:
        raise ValueError("Cannot specify both an explicit output path and in_place=True.")
    if in_place:
        return input_path
    if output_path is not None:
        return output_path
    ext = input_path.suffix or ".epub"
    return input_path.with_name(f"{input_path.stem}.{suffix}{ext}")


@dataclass(frozen=True)
class ZipEntryMeta:
    """Low-level metadata recorded from the original ZIP container."""

    filename: str
    compress_type: int
    file_size: int
    compress_size: int
    is_dir: bool


@dataclass
class EpubArchive:
    """In-memory representation of an EPUB ZIP container.

    Preserves raw entry metadata for strict container auditing while allowing
    safe, non-destructive edits and standards-compliant re-packaging.
    """

    source_path: Path
    files: dict[str, bytes]
    entries_meta: list[ZipEntryMeta]
    archive_size_bytes: int

    @classmethod
    def from_path(cls, path: Path) -> EpubArchive:
        """Load an EPUB ZIP archive from disk into memory.

        Args:
            path: Path to an existing ``.epub`` file.

        Raises:
            FileNotFoundError: If ``path`` does not exist.
            zipfile.BadZipFile: If ``path`` is not a valid ZIP archive.
        """
        resolved = Path(path)
        if not resolved.is_file():
            raise FileNotFoundError(f"EPUB file not found: {resolved}")

        archive_size = resolved.stat().st_size
        files: dict[str, bytes] = {}
        entries_meta: list[ZipEntryMeta] = []

        with zipfile.ZipFile(resolved, "r") as zf:
            for info in zf.infolist():
                is_dir = info.is_dir()
                entries_meta.append(
                    ZipEntryMeta(
                        filename=info.filename,
                        compress_type=info.compress_type,
                        file_size=info.file_size,
                        compress_size=info.compress_size,
                        is_dir=is_dir,
                    )
                )
                if not is_dir:
                    files[info.filename] = zf.read(info.filename)

        return cls(
            source_path=resolved,
            files=files,
            entries_meta=entries_meta,
            archive_size_bytes=archive_size,
        )

    def to_epub_bytes(self, *, strip_os_junk: bool = True) -> bytes:
        """Serialize the archive into a standards-compliant EPUB ZIP byte buffer.

        Guarantees that ``mimetype`` is the first entry, stored uncompressed
        (``ZIP_STORED``) with exact bytes ``b"application/epub+zip"``.
        """
        buffer = io.BytesIO()
        self._write_zip(buffer, strip_os_junk=strip_os_junk)
        return buffer.getvalue()

    def write(self, output_path: Path, *, strip_os_junk: bool = True) -> int:
        """Write a standards-compliant EPUB archive atomically to ``output_path``.

        Writes to a temporary file in the destination directory before replacing
        the target path, ensuring ``--in-place`` updates cannot corrupt the source
        if an unexpected I/O error occurs.

        Returns:
            Final written archive size in bytes.
        """
        destination = Path(output_path)
        destination.parent.mkdir(parents=True, exist_ok=True)

        fd, tmp_name = tempfile.mkstemp(
            prefix=".epubforge_",
            suffix=".tmp",
            dir=str(destination.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                self._write_zip(handle, strip_os_junk=strip_os_junk)
            os.replace(tmp_path, destination)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise

        return destination.stat().st_size

    def _write_zip(self, target: io.BytesIO | io.BufferedWriter, *, strip_os_junk: bool) -> None:
        """Write ZIP entries with EPUB packaging guarantees."""
        with zipfile.ZipFile(target, "w") as zf:
            # EPUB spec: mimetype MUST be entry #0, uncompressed, exact bytes.
            mime_info = zipfile.ZipInfo("mimetype")
            mime_info.compress_type = zipfile.ZIP_STORED
            zf.writestr(mime_info, EPUB_MIMETYPE_BYTES)

            for member_path, payload in self.files.items():
                if member_path == "mimetype" or member_path.endswith("/"):
                    continue
                if strip_os_junk and is_os_junk(member_path):
                    continue
                zf.writestr(member_path, payload, compress_type=zipfile.ZIP_DEFLATED)


def extract_epub(epub_path: Path, dest_dir: Path, *, strip_os_junk: bool = True) -> Path:
    """Safely unpack an EPUB archive to ``dest_dir`` with zip-slip protection.

    Args:
        epub_path: Source EPUB file path.
        dest_dir: Directory where archive members will be extracted.
        strip_os_junk: When ``True``, skips OS metadata files during extraction.

    Returns:
        Resolved destination directory path.

    Raises:
        ValueError: If any archive member attempts path traversal outside ``dest_dir``.
    """
    dest_resolved = Path(dest_dir).resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(epub_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            if strip_os_junk and is_os_junk(info.filename):
                continue

            clean_member = posixpath.normpath(info.filename.replace("\\", "/"))
            if clean_member.startswith("/") or clean_member.startswith(".."):
                raise ValueError(f"Unsafe archive member path: {info.filename!r}")

            target_path = (dest_resolved / clean_member).resolve()
            try:
                target_path.relative_to(dest_resolved)
            except ValueError as exc:
                raise ValueError(f"Unsafe archive member path: {info.filename!r}") from exc

            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(zf.read(info.filename))

    return dest_resolved
