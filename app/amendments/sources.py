"""Where official KBR documents are published, and what we are allowed to fetch.

Only hosts on :data:`ALLOWED_HOSTS` are ever requested (SSRF guard); redirects
that leave the list are refused. News and law-report sites (TeamLease,
Legitquest, Kerala Law Times, civil-engineering blogs) are deliberately absent:
they are hints, not official text.

Sources (verified against the live sites on 2026-12-02):

* **LSGD gazette store** (``lsgd.kerala.gov.in/wp-content/uploads/lsgd_orders_pdf``):
  the department's copy of each digitally signed Kerala Gazette notification,
  one notification per file. Preferred: clean metadata, no repeated rule text.
  New notifications are discovered through the site's gazette-notification
  feed (:data:`LSGD_GAZETTE_FEED`), so an amendment posted there is staged
  without a code change.
* **Sanketham** (``buildingpermit.lsgkerala.gov.in/Content/Rules``): the
  building-permit portal. Its files are *bundles* of several notifications
  (``2019_kpbr.pdf`` is the 2020 amendment followed by the full 2019 rules;
  ``KBR2025.pdf`` is the Municipality and the Panchayat amendments of October
  2025). They are checked after the single notifications so a bundle whose
  notifications are all known is recorded as covered instead of duplicated.
  Sanketham also holds the only official copy found of the KPBR (Amendment)
  Rules 2021 (self-certification, ``2023SCP.pdf``), which LSGD's feed lacks.

Not usable as sources: ``compose.kerala.gov.in`` (the e-Gazette) serves PDFs
only inside a browser session; ``sanchitha.ikm.in`` has no valid HTTPS; the
Sanketham home page's ``kpbr_rule.pdf`` / ``kmbr_rule.pdf`` and LSGD's
``2024/08/kmbr_rule.pdf`` are the superseded 2011 / 1999 rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, List, Optional
from urllib.parse import urlparse

from app.config import get_settings

# Sanketham: the LSGD building-permit portal (bundled rule PDFs).
RULES_BASE = "https://buildingpermit.lsgkerala.gov.in/Content/Rules/"
# LSGD website: one gazette notification per PDF.
LSGD_GAZETTE_BASE = "https://lsgd.kerala.gov.in/wp-content/uploads/lsgd_orders_pdf/"
# WordPress REST listing of LSGD's "Gazette Notifications" posts.
LSGD_GAZETTE_FEED = (
    "https://lsgd.kerala.gov.in/wp-json/wp/v2/gazette_notification"
    "?search=Building&per_page=100&orderby=date&order=desc"
    "&_fields=id,date,link,title,content,acf"
)
# The 2019 rules came into force on publication (Kerala Gazette, 8 Nov 2019);
# notifications before that amend the repealed 2011 / 1999 rules.
RULES_2019_PUBLISHED = "2019-11-08"

ALLOWED_HOSTS = frozenset(
    {
        "buildingpermit.lsgkerala.gov.in",
        "lsgkerala.gov.in",
        "lsgd.kerala.gov.in",
        "compose.kerala.gov.in",
    }
)


@dataclass(frozen=True)
class KnownSource:
    url: str
    contents: str  # what the file holds, for operators and the audit trail
    bundle: bool = False  # several notifications in one file: checked last


# Order matters: single notifications first, bundles after them.
KNOWN_SOURCES = (
    # -- Kerala Panchayat Building Rules, 2019 (KPBR) --------------------------
    KnownSource(
        LSGD_GAZETTE_BASE + "gz20191108_24872.pdf",
        "KPBR 2019, G.O.(P) 78/2019/LSGD, S.R.O. 829/2019 (the bundled corpus file)",
    ),
    KnownSource(
        LSGD_GAZETTE_BASE + "gz20201001_27700.pdf",
        "KPBR (Amendment) Rules 2020, G.O.(P) 56/2020/LSGD, S.R.O. 638/2020",
    ),
    KnownSource(
        RULES_BASE + "2023SCP.pdf",
        "KPBR (Amendment) Rules 2021, G.O.(Ms.) 120/2021/LSGD, S.R.O. 482/2021 "
        "(self-certification for low-risk buildings, Rules 19A-19F; not on the "
        "LSGD feed)",
    ),
    KnownSource(
        LSGD_GAZETTE_BASE + "gz20230119_33861.pdf",
        "KPBR (Amendment) Rules 2023, G.O.(P) 10/2023/LSGD, S.R.O. 101/2023",
    ),
    KnownSource(
        LSGD_GAZETTE_BASE + "gz20251029_39868.pdf",
        "KPBR (Amendment) Rules 2025, G.O.(P) 54/2025/LSGD, S.R.O. 1241/2025 "
        "(supersedes G.O.(P) 15/2025)",
    ),
    # -- Kerala Municipality Building Rules, 2019 (KMBR) -----------------------
    KnownSource(
        LSGD_GAZETTE_BASE + "gz20191108_24873.pdf",
        "KMBR 2019, G.O.(P) 77/2019/LSGD, S.R.O. 828/2019",
    ),
    KnownSource(
        LSGD_GAZETTE_BASE + "gz20230119_33860.pdf",
        "KMBR (Amendment) Rules 2023, G.O.(P) 9/2023/LSGD, S.R.O. 100/2023",
    ),
    KnownSource(
        LSGD_GAZETTE_BASE + "gz20251029_39867.pdf",
        "KMBR (Amendment) Rules 2025, G.O.(P) 53/2025/LSGD, S.R.O. 1240/2025 "
        "(supersedes G.O.(P) 16/2025)",
    ),
    # -- Sanketham bundles -----------------------------------------------------
    KnownSource(
        RULES_BASE + "2019_kpbr.pdf",
        "Bundle: KPBR (Amendment) Rules 2020 + KPBR 2019",
        bundle=True,
    ),
    KnownSource(
        RULES_BASE + "2019_kmbr.pdf",
        "Bundle: KMBR (Amendment) Rules 2020 (G.O.(P) 57/2020; the only official "
        "copy found) + KMBR 2019",
        bundle=True,
    ),
    KnownSource(
        RULES_BASE + "KBR2025.pdf",
        "Bundle: KMBR + KPBR (Amendment) Rules 2025 (G.O.(P) 53 and 54/2025)",
        bundle=True,
    ),
)
KNOWN_RULE_URLS = tuple(s.url for s in KNOWN_SOURCES)

# A building-rules notification in the LSGD feed is titled with the rules' own
# name ("Kerala Panchayat Building (Amendment) Rules, 2025."). Titles that only
# mention the rules (e.g. a 2019 exemption for the Kochi Water Metro under the
# repealed 1999/2011 rules) and Regularisation rules are different instruments.
_FEED_TITLE_RE = re.compile(
    r"^\W*(?:the\s+)?Kerala\s+(?:Panchayat|Municipality)\s+Buildings?\s*"
    r"(?:\(\s*Amendment\s*\)\s*)?Rules",
    re.IGNORECASE,
)
_FEED_EXCLUDE_RE = re.compile(r"Regulari[sz]", re.IGNORECASE)
_PDF_LINK_RE = re.compile(r"https://[^\s\"'<>]+?\.pdf", re.IGNORECASE)


@dataclass(frozen=True)
class Candidate:
    url: str
    required: bool  # False -> a 404 is normal (probing for a new annual file)


def is_allowed_url(url: str) -> bool:
    parts = urlparse(url)
    return parts.scheme == "https" and (parts.hostname or "").lower() in ALLOWED_HOSTS


def parse_gazette_feed(payload: Any) -> List[str]:
    """PDF URLs of building-rule notifications in an LSGD feed response.

    Keeps posts dated on or after the 2019 rules whose title is a Panchayat /
    Municipality Building (Amendment) Rules notification, and only links to
    allowlisted hosts. Anything unexpected in the payload is skipped.
    """
    if not isinstance(payload, list):
        return []
    out: List[str] = []
    for post in payload:
        if not isinstance(post, dict):
            continue
        title = post.get("title")
        title = (
            title.get("rendered", "") if isinstance(title, dict) else str(title or "")
        )
        if not _FEED_TITLE_RE.match(title) or _FEED_EXCLUDE_RE.search(title):
            continue
        if str(post.get("date") or "")[:10] < RULES_2019_PUBLISHED:
            continue
        # The PDF is the post's ACF "upload_pdf" field; links in the body are a fallback.
        acf = post.get("acf")
        links = [acf.get("upload_pdf")] if isinstance(acf, dict) else []
        content = post.get("content")
        html = content.get("rendered", "") if isinstance(content, dict) else ""
        links += _PDF_LINK_RE.findall(html)
        for url in links:
            if not isinstance(url, str):
                continue
            url = url.strip().replace("&amp;", "&")
            if url.lower().endswith(".pdf") and is_allowed_url(url) and url not in out:
                out.append(url)
    return out


def candidate_urls(
    now: Optional[datetime] = None, discovered: Iterable[str] = ()
) -> List[Candidate]:
    """URLs to check, single notifications before bundles.

    Known LSGD notifications, then ones ``discovered`` from the LSGD feed, then
    the Sanketham bundles and ``KBR<year>.pdf`` probes, then configured extras.
    """
    now = now or datetime.now(timezone.utc)
    out: List[Candidate] = []
    seen = set()

    def add(url: str, required: bool) -> None:
        if url not in seen and is_allowed_url(url):
            out.append(Candidate(url, required))
            seen.add(url)

    singles = [s.url for s in KNOWN_SOURCES if not s.bundle]
    bundles = [s.url for s in KNOWN_SOURCES if s.bundle]
    for url in singles:
        add(url, True)
    for url in discovered:
        add(url, True)
    for url in bundles:
        add(url, True)
    # Sanketham publishes yearly bundles as KBR<year>.pdf; probe this year and next.
    for year in (now.year, now.year + 1):
        add(f"{RULES_BASE}KBR{year}.pdf", False)
    for raw in get_settings().amendment_extra_urls.split(","):
        if raw.strip():
            add(raw.strip(), True)
    return out
