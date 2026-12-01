"""Where official KBR documents are published, and what we are allowed to fetch.

Only hosts on :data:`ALLOWED_HOSTS` are ever requested (SSRF guard); redirects
that leave the list are refused. News sites (TeamLease, Legitquest, Kerala Law
Times) are deliberately absent: they are hints, not official text.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlparse

from app.config import get_settings

# Sanketham: the LSGD building-permit portal that hosts consolidated rule PDFs.
RULES_BASE = "https://buildingpermit.lsgkerala.gov.in/Content/Rules/"

ALLOWED_HOSTS = frozenset(
    {
        "buildingpermit.lsgkerala.gov.in",
        "lsgkerala.gov.in",
        "lsgd.kerala.gov.in",
        "compose.kerala.gov.in",
    }
)

# Known stable PDFs (consolidated rule texts).
KNOWN_RULE_URLS = (
    RULES_BASE + "2019_kpbr.pdf",
    RULES_BASE + "2019_kmbr.pdf",
    RULES_BASE + "KBR2025.pdf",
)


@dataclass(frozen=True)
class Candidate:
    url: str
    required: bool  # False -> a 404 is normal (probing for a new annual file)


def is_allowed_url(url: str) -> bool:
    parts = urlparse(url)
    return parts.scheme == "https" and (parts.hostname or "").lower() in ALLOWED_HOSTS


def candidate_urls(now: Optional[datetime] = None) -> List[Candidate]:
    """URLs to check: known PDFs, ``KBR<year>.pdf`` probes, configured extras."""
    now = now or datetime.now(timezone.utc)
    out: List[Candidate] = [Candidate(u, True) for u in KNOWN_RULE_URLS]
    seen = {c.url for c in out}
    # Consolidated rules appear as KBR<year>.pdf; probe this year and next.
    for year in (now.year, now.year + 1):
        url = f"{RULES_BASE}KBR{year}.pdf"
        if url not in seen:
            out.append(Candidate(url, False))
            seen.add(url)
    for raw in get_settings().amendment_extra_urls.split(","):
        url = raw.strip()
        if url and url not in seen and is_allowed_url(url):
            out.append(Candidate(url, True))
            seen.add(url)
    return out
