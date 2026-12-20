"""Best-effort text extraction for common binary document types.

Keeps ``file_read`` useful for PDF / Word / PowerPoint / Excel by dispatching
to a per-extension extractor instead of rejecting the file as binary. Output is
normalized plain text (structure, images, charts and layout are lost); richer or
multimodal handling is intentionally out of scope for this minimal layer.

Extractors import their backing library lazily so a missing package degrades to
a clear ``ExtractionError`` rather than an import failure at module load.
"""

from __future__ import annotations

import zipfile
from collections.abc import Callable
from pathlib import Path

DOCUMENT_EXTENSIONS = frozenset({".pdf", ".docx", ".pptx", ".xlsx"})
MAX_DOCUMENT_FILE_BYTES = 50 * 1024 * 1024
MAX_DOCUMENT_ZIP_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_DOCUMENT_ZIP_ENTRIES = 10_000
MAX_DOCUMENT_TEXT_CHARS = 4 * 1024 * 1024
MAX_XLSX_SCANNED_ROWS = 100_000


class ExtractionError(RuntimeError):
    """Raised when a document cannot be extracted (missing lib, corrupt, etc.)."""


def is_document(path: str | Path) -> bool:
    """True when ``path`` has an extension handled by an extractor."""
    return Path(path).suffix.lower() in DOCUMENT_EXTENSIONS


def _check_office_zip_safe(path: Path) -> None:
    """Reject Office zip-bombs before opening them in python-docx/pptx/openpyxl."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCUMENT_ZIP_ENTRIES:
                raise ExtractionError(
                    f"document archive has too many entries ({len(infos)} > {MAX_DOCUMENT_ZIP_ENTRIES})"
                )
            uncompressed = sum(max(0, int(info.file_size)) for info in infos)
            if uncompressed > MAX_DOCUMENT_ZIP_UNCOMPRESSED_BYTES:
                mb = uncompressed / (1024 * 1024)
                cap_mb = MAX_DOCUMENT_ZIP_UNCOMPRESSED_BYTES / (1024 * 1024)
                raise ExtractionError(
                    f"document uncompressed payload is too large ({mb:.1f} MiB > {cap_mb:.0f} MiB limit)"
                )
    except zipfile.BadZipFile as exc:
        raise ExtractionError(f"invalid or corrupt office archive: {exc}") from exc


def extract_text(path: str | Path) -> str:
    """Extract normalized plain text from a supported document.

    Raises ``ExtractionError`` for unsupported types, missing libraries, or
    parse failures.
    """
    ext = Path(path).suffix.lower()
    extractor = _EXTRACTORS.get(ext)
    if extractor is None:
        raise ExtractionError(f"unsupported document type: {ext or '(none)'}")
    target = Path(path)
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise ExtractionError(f"cannot stat {ext} document: {exc}") from exc
    if size > MAX_DOCUMENT_FILE_BYTES:
        size_mb = size / (1024 * 1024)
        cap_mb = MAX_DOCUMENT_FILE_BYTES / (1024 * 1024)
        raise ExtractionError(
            f"document is too large for file_read ({size_mb:.1f} MiB > {cap_mb:.0f} MiB limit); "
            "inspect it with a streaming Python script instead."
        )
    if ext in {".docx", ".pptx", ".xlsx"}:
        _check_office_zip_safe(target)
    try:
        text = extractor(target)
    except ExtractionError:
        raise
    except Exception as exc:  # noqa: BLE001 - normalize any parser failure
        raise ExtractionError(f"failed to extract {ext} document: {exc}") from exc
    if len(text) > MAX_DOCUMENT_TEXT_CHARS:
        return text[:MAX_DOCUMENT_TEXT_CHARS] + "\n... [document text truncated due to size limit]"
    return text


def _missing(lib: str, pip_name: str) -> ExtractionError:
    return ExtractionError(
        f"{lib} is required to read this file but is not installed (pip package: {pip_name})."
    )


def _extract_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise _missing("pypdf", "pypdf") from exc
    reader = PdfReader(str(path))
    parts: list[str] = []
    total = 0
    for index, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        block = f"--- page {index} ---\n{text or '(no extractable text)'}"
        parts.append(block)
        total += len(block)
        if total >= MAX_DOCUMENT_TEXT_CHARS:
            parts.append("... [document text truncated due to size limit]")
            break
    return "\n\n".join(parts)


def _extract_docx(path: Path) -> str:
    try:
        import docx  # python-docx
    except ImportError as exc:
        raise _missing("python-docx", "python-docx") from exc
    document = docx.Document(str(path))
    lines: list[str] = []
    total = 0
    for paragraph in document.paragraphs:
        lines.append(paragraph.text)
        total += len(paragraph.text)
        if total >= MAX_DOCUMENT_TEXT_CHARS:
            lines.append("... [document text truncated due to size limit]")
            return "\n".join(lines)
    for table in document.tables:
        for row in table.rows:
            line = "\t".join(cell.text.strip() for cell in row.cells)
            lines.append(line)
            total += len(line)
            if total >= MAX_DOCUMENT_TEXT_CHARS:
                lines.append("... [document text truncated due to size limit]")
                return "\n".join(lines)
    return "\n".join(lines)


def _extract_pptx(path: Path) -> str:
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise _missing("python-pptx", "python-pptx") from exc
    presentation = Presentation(str(path))
    parts: list[str] = []
    total = 0
    for index, slide in enumerate(presentation.slides, start=1):
        chunks: list[str] = []
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            for paragraph in shape.text_frame.paragraphs:
                text = "".join(run.text for run in paragraph.runs)
                if text.strip():
                    chunks.append(text)
        block = f"--- slide {index} ---\n" + ("\n".join(chunks) or "(no text)")
        parts.append(block)
        total += len(block)
        if total >= MAX_DOCUMENT_TEXT_CHARS:
            parts.append("... [document text truncated due to size limit]")
            break
    return "\n\n".join(parts)


def _extract_xlsx(path: Path) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise _missing("openpyxl", "openpyxl") from exc
    workbook = load_workbook(str(path), read_only=True, data_only=True)
    try:
        parts: list[str] = []
        total = 0
        scanned_rows = 0
        truncated = False
        for worksheet in workbook.worksheets:
            rows: list[str] = []
            for row in worksheet.iter_rows(values_only=True):
                scanned_rows += 1
                if scanned_rows > MAX_XLSX_SCANNED_ROWS:
                    rows.append("... [spreadsheet truncated due to row scan limit]")
                    truncated = True
                    break
                cells = ["" if value is None else str(value) for value in row]
                if any(cell != "" for cell in cells):
                    line = "\t".join(cells)
                    rows.append(line)
                    total += len(line)
                    if total >= MAX_DOCUMENT_TEXT_CHARS:
                        rows.append("... [document text truncated due to size limit]")
                        truncated = True
                        break
            parts.append(f"--- sheet: {worksheet.title} ---\n" + "\n".join(rows))
            if truncated:
                break
        return "\n\n".join(parts)
    finally:
        workbook.close()


_EXTRACTORS: dict[str, Callable[[Path], str]] = {
    ".pdf": _extract_pdf,
    ".docx": _extract_docx,
    ".pptx": _extract_pptx,
    ".xlsx": _extract_xlsx,
}
