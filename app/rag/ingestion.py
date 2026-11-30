"""Document ingestion: read Kerala Building Rules and building-plan uploads.

Supports plain text and text-based PDFs. Image and image-only-PDF floor plans are
handled via the opt-in OCR pipeline (app/rag/ocr.py, plan.md Phase 3) — gated behind
``Settings.ocr_enabled`` so a box without Tesseract still boots and behaves exactly
as before unless OCR is explicitly enabled.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Tuple

from app.config import get_settings

# Extensions we know how to read directly (no OCR required).
_TEXT_EXTS = {".txt", ".md", ".text"}
_PDF_EXTS = {".pdf"}

# Image suffixes routed to the OCR pipeline when ``Settings.ocr_enabled`` is on.
# Mirrors app.rag.ocr.IMAGE_EXTS but kept as a literal set here so this module
# stays importable without the OCR deps.
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp"}

# Sentence boundary: end-of-sentence punctuation (optionally followed by a
# closing quote/bracket) then whitespace. Legal/rule text uses ".", ";", ":",
# and clause numbers, so we keep the split conservative to avoid cutting across
# sub-clauses like "8.1.2" (no whitespace after the dot).
_SENTENCE_RE = re.compile(r"(?<=[.!?;])\s+(?=[A-Z0-9(\"'])")

# Rule/section header patterns at the start of a chunk (case-insensitive).
# Covers "Rule 12", "Rules 12(3)", "Section 5.3", "Sec. 5.3", "Clause 4",
# "Annexure II", and a bare leading clause number like "5.3." / "5.3 ".
_RULE_HEADER_RES = (
    re.compile(
        r"^\s*(?:rule[s]?|section|sec\.?|clause|sub-?rule|article)\s+"
        r"([A-Za-z0-9]+(?:[.\-][A-Za-z0-9]+)*(?:\(\w+\))?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(annexure|schedule|appendix|chapter|part)\s+([A-Za-z0-9IVX]+)",
        re.IGNORECASE,
    ),
    re.compile(r"^\s*((?:\d+\.)+\d*)\s"),
)


def extract_rule_id(chunk: str) -> str | None:
    """Best-effort detection of a rule/section identifier at the head of a chunk.

    Returns a normalised identifier string (e.g. ``"Rule 12"``, ``"5.3"``,
    ``"Annexure II"``) when the chunk opens with a recognisable header, else
    ``None``. Pure regex — token-free and offline.
    """
    if not chunk:
        return None
    head = chunk.lstrip()[:120]

    m = _RULE_HEADER_RES[0].match(head)
    if m:
        label = head[: m.start(1)].strip()
        return f"{label} {m.group(1)}".replace("  ", " ")

    m = _RULE_HEADER_RES[1].match(head)
    if m:
        return f"{m.group(1).capitalize()} {m.group(2)}"

    m = _RULE_HEADER_RES[2].match(head)
    if m:
        return m.group(1).rstrip(".")

    return None


def _read_pdf_pages(path: Path) -> List[str]:
    """Text of each PDF page, in order (empty string for an image-only page)."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    return [page.extract_text() or "" for page in reader.pages]


def _read_pdf(path: Path) -> str:
    return "\n".join(_read_pdf_pages(path))


def load_kbr_pages(
    data_dir: Path | None = None,
) -> List[Tuple[str, List[str], bool]]:
    """Return ``(source_name, pages, paged)`` for every readable KBR file.

    ``pages`` is the text of each page for a PDF (``paged`` True) and a
    single-element list for a text file, so structure-aware chunking can record
    page numbers where they exist.
    """
    settings = get_settings()
    canonical_dir = settings.kbr_data_dir.resolve()
    target_dir = Path(data_dir or canonical_dir).resolve()
    try:
        is_safe = target_dir == canonical_dir or target_dir.is_relative_to(
            canonical_dir
        )
    except (ValueError, AttributeError):
        is_safe = target_dir == canonical_dir or canonical_dir in target_dir.parents
    if not is_safe:
        raise ValueError(f"data_dir must be within {canonical_dir}")
    if not target_dir.exists():
        return []

    docs: List[Tuple[str, List[str], bool]] = []
    for path in sorted(target_dir.iterdir()):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        try:
            if suffix in _TEXT_EXTS:
                pages = [path.read_text(encoding="utf-8", errors="ignore")]
                paged = False
            elif suffix in _PDF_EXTS:
                pages = _read_pdf_pages(path)
                paged = True
            else:
                continue
        except Exception as exc:  # noqa: BLE001 - skip unreadable files
            print(f"[ingest] skipped {path.name}: {exc}")
            continue
        if any(page.strip() for page in pages):
            docs.append((path.name, pages, paged))
    return docs


def load_kbr_documents(data_dir: Path | None = None) -> List[Tuple[str, str]]:
    """Return list of (text, source_name) for every readable file in data_dir."""
    return [
        ("\n".join(pages), source) for source, pages, _paged in load_kbr_pages(data_dir)
    ]


def split_sentences(text: str) -> List[str]:
    """Split normalised text into sentences.

    Whitespace is collapsed first so the boundary regex sees single spaces.
    This is deliberately conservative: it avoids splitting on the periods in
    rule/clause numbers ("8.1.2") because those are not followed by whitespace.
    """
    norm = re.sub(r"\s+", " ", text).strip()
    if not norm:
        return []
    return [s for s in _SENTENCE_RE.split(norm) if s]


def _hard_split(sentence: str, size: int, overlap: int) -> List[str]:
    """Fallback char-window split for a single over-long sentence."""
    step = max(1, size - overlap)
    parts: List[str] = []
    for start in range(0, len(sentence), step):
        piece = sentence[start : start + size]
        if piece:
            parts.append(piece)
        if start + size >= len(sentence):
            break
    return parts


def chunk_sentences(
    text: str, size: int | None = None, overlap: int | None = None
) -> List[str]:
    """Split text into chunks that never cut across a sentence boundary.

    Sentences are packed greedily into ``size``-bounded chunks. To preserve
    local context across boundaries, each new chunk re-includes the trailing
    sentences of the previous chunk up to ``overlap`` characters. A single
    sentence longer than ``size`` falls back to a char-window split so we never
    emit a chunk larger than ``size``.
    """
    settings = get_settings()
    size = size or settings.chunk_size
    overlap = overlap if overlap is not None else settings.chunk_overlap
    overlap = max(0, min(overlap, size - 1))

    sentences = split_sentences(text)
    if not sentences:
        return []

    chunks: List[str] = []
    current: List[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if current:
            chunks.append(" ".join(current).strip())
        current = []
        current_len = 0

    def seed_overlap(closed: List[str]) -> None:
        """Re-include trailing sentences of the just-closed chunk so context
        carries across the boundary, up to ``overlap`` characters."""
        nonlocal current, current_len
        tail: List[str] = []
        tail_len = 0
        for s in reversed(closed):
            extra = len(s) if tail_len == 0 else tail_len + 1 + len(s)
            if tail and extra > overlap:
                break
            tail.insert(0, s)
            tail_len = extra
        current = tail
        current_len = sum(len(s) for s in tail) + max(0, len(tail) - 1)

    for sentence in sentences:
        if len(sentence) > size:
            # Over-long sentence: close the chunk and hard-split the sentence.
            flush()
            chunks.extend(_hard_split(sentence, size, overlap))
            continue

        added = len(sentence) if current_len == 0 else current_len + 1 + len(sentence)
        if added > size and current:
            closed = current
            flush()
            seed_overlap(closed)

        current.append(sentence)
        current_len = (
            len(sentence) if current_len == 0 else current_len + 1 + len(sentence)
        )

    flush()
    return [c for c in chunks if c]


def chunk_text(
    text: str, size: int | None = None, overlap: int | None = None
) -> List[str]:
    """Split text into overlapping chunks.

    Defaults to sentence-aware chunking so retrieved excerpts are coherent
    whole sentences/clauses rather than arbitrary character windows.
    """
    return chunk_sentences(text, size=size, overlap=overlap)


# A text PDF with fewer extractable characters than this is treated as a scan.
_MIN_PDF_TEXT_CHARS = 40


def _ocr_image_plan(path: Path) -> str:
    """OCR an image floor plan to text (layout-aware, plain-text fallback)."""
    from app.rag.ocr import image_to_layout_text, normalize_ocr_text

    text, _note = image_to_layout_text(path, fallback_to_plain=True)
    return normalize_ocr_text(text)


def _ocr_pdf_plan(path: Path) -> str:
    """OCR every page of a scanned / image-only PDF plan."""
    from app.rag.ocr import normalize_ocr_text, pdf_images_to_text

    return normalize_ocr_text(pdf_images_to_text(path))


def load_plan_text(path: Path) -> str:
    """Extract text from an uploaded building-plan file.

    ``.txt/.md`` are read verbatim (byte-identical) and ``.pdf`` defaults to the
    text extractor (:func:`_read_pdf`). Image plans (``.png/.jpg/.jpeg/.tiff/.tif/
    .bmp/.webp``) go through the opt-in OCR pipeline **only** when
    ``Settings.ocr_enabled`` is True; otherwise a clear ``ValueError`` is raised so
    the caller can tell the user OCR is disabled/unsupported. This preserves the
    ``Path -> str`` contract consumed by ``RAGSystem.check_plan_file``.
    """
    suffix = path.suffix.lower()
    if suffix in _TEXT_EXTS:
        return path.read_text(encoding="utf-8", errors="ignore")
    if suffix in _PDF_EXTS:
        pages = _read_pdf_pages(path)
        text = "\n".join(pages)
        settings = get_settings()
        # Scanned / image-only PDF: no usable text layer, so OCR it at upload time.
        if len(text.strip()) < _MIN_PDF_TEXT_CHARS and settings.ocr_enabled:
            if len(pages) > settings.ocr_max_pages:
                raise ValueError(
                    f"Scanned PDF has {len(pages)} pages; OCR is limited to "
                    f"{settings.ocr_max_pages} (OCR_MAX_PAGES). Split the plan."
                )
            try:
                ocr_text = _ocr_pdf_plan(path)
            except RuntimeError:
                if text.strip():
                    return text  # short text PDF: keep what we already read
                raise
            return ocr_text or text
        return text
    if suffix in _IMAGE_EXTS:
        if not get_settings().ocr_enabled:
            raise ValueError(
                f"Plan file '{suffix}' is an image and requires OCR, but OCR is "
                "disabled. Set OCR_ENABLED=true (OCR_PROVIDER=nim for PaddleOCR "
                "on NVIDIA NIM, or tesseract), or upload a text/PDF plan."
            )
        try:
            return _ocr_image_plan(path)
        except RuntimeError:
            raise
        except Exception as exc:  # noqa: BLE001 - unreadable / corrupt image
            raise ValueError(f"OCR failed: {exc}") from exc
    raise ValueError(f"Unsupported plan file type: {suffix}")
