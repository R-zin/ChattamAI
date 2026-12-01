"""Read notification metadata (G.O. number, date, supersession) from a PDF."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import List, Optional

_GO_RE = re.compile(r"No\.?\s*(\d{1,4})\s*/\s*(\d{4})\s*/\s*LSGD", re.IGNORECASE)
_SRO_RE = re.compile(
    r"S\.?\s*R\.?\s*O\.?\s*No\.?\s*(\d{1,4})\s*/\s*(\d{4})", re.IGNORECASE
)
_DATE_RE = re.compile(
    r"Dated,?\s*(?:Thiruvananthapuram,?\s*)?(\d{1,2}\s*(?:st|nd|rd|th)?,?\s+[A-Za-z]+,?\s+\d{4})",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(
    r"Kerala\s+(Panchayat|Municipality)\s+Building[^.\n]{0,90}?Rules,?\s*\d{4}",
    re.IGNORECASE,
)
_SUPERSESSION_RE = re.compile(
    r"in\s+supersession\s+of(.{0,400})", re.IGNORECASE | re.DOTALL
)


@dataclass
class AmendmentMeta:
    rulebook: Optional[str] = None
    title: Optional[str] = None
    go_number: Optional[str] = None
    notification_date: Optional[str] = None
    supersedes: List[str] = field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def parse_notification_text(text: str) -> AmendmentMeta:
    """Extract metadata from the first pages of a gazette notification."""
    t = _norm(text)
    meta = AmendmentMeta()

    go = _GO_RE.search(t)
    if go:
        meta.go_number = f"{int(go.group(1))}/{go.group(2)}/LSGD"
    date = _DATE_RE.search(t)
    if date:
        meta.notification_date = _norm(date.group(1)).replace(" ,", ",")
    title = _TITLE_RE.search(t)
    if title:
        meta.title = _norm(title.group(0))
        meta.rulebook = "kpbr" if title.group(1).lower() == "panchayat" else "kmbr"

    sup = _SUPERSESSION_RE.search(t)
    if sup:
        window = sup.group(1)
        found = [f"{int(a)}/{b}/LSGD" for a, b in _GO_RE.findall(window)]
        found += [f"S.R.O. {int(a)}/{b}" for a, b in _SRO_RE.findall(window)]
        meta.supersedes = [x for x in dict.fromkeys(found) if x != meta.go_number]
    return meta


def parse_notification_pdf(content: bytes, max_pages: int = 3) -> AmendmentMeta:
    """Metadata from the first ``max_pages`` pages; empty meta if unreadable."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        text = "\n".join(
            (page.extract_text() or "") for page in reader.pages[:max_pages]
        )
    except Exception:  # noqa: BLE001 - metadata is best-effort
        return AmendmentMeta()
    return parse_notification_text(text)
