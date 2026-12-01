"""Safe download of an official PDF: allowlisted hosts, size cap, PDF check."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urljoin

import httpx

from app.amendments.sources import is_allowed_url

logger = logging.getLogger(__name__)

MAX_BYTES = 25 * 1024 * 1024
MAX_REDIRECTS = 3
USER_AGENT = "KBR-Compliance-Checker/1.0 (+official rule sync)"


class FetchError(Exception):
    """The document could not be fetched or is not a usable PDF."""


@dataclass
class Fetched:
    url: str
    content: bytes
    sha256: str
    etag: Optional[str]
    last_modified: Optional[str]


def fetch_pdf(
    url: str,
    *,
    etag: Optional[str] = None,
    last_modified: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Optional[Fetched]:
    """Download ``url``; None when it does not exist (404) or is unchanged (304).

    Raises :class:`FetchError` for a disallowed host/redirect, an oversized body,
    a non-PDF body, or any other HTTP / network failure.
    """
    if not is_allowed_url(url):
        raise FetchError(f"URL is not on the official-source allowlist: {url}")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/pdf,*/*;q=0.5"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    own_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0))
    try:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            try:
                with http.stream(
                    "GET", current, headers=headers, follow_redirects=False
                ) as resp:
                    if resp.is_redirect:
                        nxt = urljoin(current, resp.headers.get("location", ""))
                        if not is_allowed_url(nxt):
                            raise FetchError(f"Redirect leaves allowlist: {nxt}")
                        current = nxt
                        continue
                    if resp.status_code in (304, 404):
                        return None
                    if resp.status_code != 200:
                        raise FetchError(f"HTTP {resp.status_code} for {current}")
                    declared = resp.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > MAX_BYTES:
                        raise FetchError("Document exceeds the 25 MB limit.")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise FetchError("Document exceeds the 25 MB limit.")
                    content = bytes(body)
                    if not content.lstrip().startswith(b"%PDF"):
                        raise FetchError(f"Not a PDF (missing %PDF header): {current}")
                    return Fetched(
                        url=url,
                        content=content,
                        sha256=hashlib.sha256(content).hexdigest(),
                        etag=resp.headers.get("etag"),
                        last_modified=resp.headers.get("last-modified"),
                    )
            except httpx.HTTPError as exc:
                raise FetchError(f"Network error for {current}: {exc}") from exc
        raise FetchError("Too many redirects.")
    finally:
        if own_client:
            http.close()
