"""Safe download from official sources: allowlisted hosts, size cap, type check."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin

import httpx

from app.amendments.sources import is_allowed_url

logger = logging.getLogger(__name__)

MAX_BYTES = 25 * 1024 * 1024
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
USER_AGENT = "KBR-Compliance-Checker/1.0 (+official rule sync)"


class FetchError(Exception):
    """The document could not be fetched or is not usable."""


@dataclass
class Fetched:
    url: str
    content: bytes
    sha256: str
    etag: Optional[str]
    last_modified: Optional[str]


def _get(
    url: str,
    headers: Dict[str, str],
    client: Optional[httpx.Client],
    max_bytes: int,
) -> Optional[Tuple[httpx.Headers, bytes]]:
    """GET ``url`` following only allowlisted redirects.

    Returns ``(headers, body)`` for a 200, None for 304/404, and raises
    :class:`FetchError` for anything else (disallowed host or redirect, an
    oversized body, another HTTP status, a network failure).
    """
    if not is_allowed_url(url):
        raise FetchError(f"URL is not on the official-source allowlist: {url}")
    limit_mb = max_bytes // (1024 * 1024)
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
                    if declared and declared.isdigit() and int(declared) > max_bytes:
                        raise FetchError(f"Response exceeds the {limit_mb} MB limit.")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise FetchError(
                                f"Response exceeds the {limit_mb} MB limit."
                            )
                    return resp.headers, bytes(body)
            except httpx.HTTPError as exc:
                raise FetchError(f"Network error for {current}: {exc}") from exc
        raise FetchError("Too many redirects.")
    finally:
        if own_client:
            http.close()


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
    headers = {"User-Agent": USER_AGENT, "Accept": "application/pdf,*/*;q=0.5"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    got = _get(url, headers, client, MAX_BYTES)
    if got is None:
        return None
    resp_headers, content = got
    if not content.lstrip().startswith(b"%PDF"):
        raise FetchError(f"Not a PDF (missing %PDF header): {url}")
    return Fetched(
        url=url,
        content=content,
        sha256=hashlib.sha256(content).hexdigest(),
        etag=resp_headers.get("etag"),
        last_modified=resp_headers.get("last-modified"),
    )


def fetch_json(url: str, *, client: Optional[httpx.Client] = None) -> Any:
    """GET a JSON document (e.g. the LSGD gazette feed) from an allowlisted host.

    A 404 is an error here: a feed that disappears must be noticed.
    """
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    got = _get(url, headers, client, MAX_JSON_BYTES)
    if got is None:
        raise FetchError(f"Feed not found: {url}")
    try:
        return json.loads(got[1].decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise FetchError(f"Feed is not valid JSON: {url}") from exc
