"""Rebuild tests/fixtures/gazette_rule_pages.json from the official gazettes.

Every page cited by app/rules/data/kbr_rules.json is extracted from the cited
PDF so tests/test_rule_data.py can check the rule values against the gazette
text offline. Run it after editing the rule data or when a new amendment is
added:

    python scripts/refresh_gazette_fixture.py            # downloads (allowlisted hosts only)
    python scripts/refresh_gazette_fixture.py --from-dir ~/kbr_pdfs   # PDFs saved under their URL file names
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Set
from urllib.parse import urlparse

import fitz  # PyMuPDF

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATA = ROOT / "app" / "rules" / "data" / "kbr_rules.json"
FIXTURE = ROOT / "tests" / "fixtures" / "gazette_rule_pages.json"
FOOTER = "This is a digitally signed Gazette."


def _sources(node) -> Iterator[dict]:
    if isinstance(node, dict):
        if "doc" in node and "pages" in node:
            yield node
        for value in node.values():
            yield from _sources(value)
    elif isinstance(node, list):
        for item in node:
            yield from _sources(item)


def cited_pages(data: dict) -> Dict[str, Dict[str, object]]:
    """``{doc_id: {"url": ..., "pages": {...}}}`` for every cited page."""
    out: Dict[str, Dict[str, object]] = {}
    for book in data["rulebooks"].values():
        for src in _sources(book):
            doc = book["documents"][src["doc"]]
            entry = out.setdefault(src["doc"], {"url": doc["url"], "pages": set()})
            entry["pages"].update(src["pages"])  # type: ignore[union-attr]
    return out


def strip_footer(text: str, page: int) -> str:
    """Drop the gazette footer (and the page number printed above it)."""
    lines = text.splitlines()
    if FOOTER in (line.strip() for line in lines):
        idx = [line.strip() for line in lines].index(FOOTER)
        head = lines[:idx]
        while head and not head[-1].strip():
            head.pop()
        if head and head[-1].strip() == str(page):
            head.pop()
        lines = head
    return "\n".join(lines).strip() + "\n"


def load_pdf(url: str, from_dirs: List[Path]) -> bytes:
    name = Path(urlparse(url).path).name
    for folder in from_dirs:
        candidate = folder / name
        if candidate.is_file():
            return candidate.read_bytes()
    from app.amendments.fetcher import fetch_pdf

    fetched = fetch_pdf(url)
    if fetched is None:
        raise SystemExit(f"Not found: {url}")
    return fetched.content


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-dir", action="append", type=Path, default=[])
    args = parser.parse_args(argv)

    data = json.loads(DATA.read_text(encoding="utf-8"))
    documents = {}
    for doc_id, entry in sorted(cited_pages(data).items()):
        content = load_pdf(entry["url"], args.from_dir)  # type: ignore[arg-type]
        pages: Set[int] = entry["pages"]  # type: ignore[assignment]
        with fitz.open(stream=content, filetype="pdf") as pdf:
            texts = {
                str(p): strip_footer(pdf[p - 1].get_text("text"), p)
                for p in sorted(pages)
            }
        documents[doc_id] = {
            "url": entry["url"],
            "sha256": hashlib.sha256(content).hexdigest(),
            "pages": texts,
        }
        print(f"{doc_id}: pages {sorted(pages)}")

    FIXTURE.write_text(
        json.dumps(
            {
                "generated_by": "scripts/refresh_gazette_fixture.py",
                "documents": documents,
            },
            ensure_ascii=False,
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {FIXTURE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
