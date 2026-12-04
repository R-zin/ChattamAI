"""Read notification metadata (G.O. number, date, S.R.O., supersession) from a PDF.

A Kerala Gazette notification names its own G.O. right next to the line
``Dated, Thiruvananthapuram, <date>``; every other G.O. in the preamble is a
reference (``issued under notification G.O.(P) No. 78/2019/LSGD dated ...``).
So each notification is located by that anchor, and its own G.O. is the one
nearest the anchor that is not a reference. One PDF can hold several
notifications: the LSGD portal's ``KBR2025.pdf`` carries the Municipality and
the Panchayat amendments back to back, and ``2019_kpbr.pdf`` is the 2020
amendment followed by the 2019 rules. Each is reported separately in
:attr:`AmendmentMeta.notifications`; the top-level fields summarise them.

The gazette masthead (``KERALA GAZETTE ... S.R.O. No. 829/2019 This is a
digitally signed Gazette ...``) is printed into the middle of the preamble at
page breaks; it gives the notification's own S.R.O. number and is removed
before the supersession clause is read, so that number is not mistaken for a
superseded one.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# "No.7 8/2019" and "No. 82 9/2019": text extraction splits digits with a space.
_NUM = r"(\d{1,4}(?: \d{1,3})?)"
_GO_RE = re.compile(
    r"G\.?\s*O\.?\s*\(\s*(?:P|Ms)\s*\.?\s*\)\s*\.?\s*No\.?\s*"
    + _NUM
    + r"\s*/\s*(\d{4})\s*/\s*LSGD",
    re.IGNORECASE,
)
# Looser form used inside a supersession clause ("issued under G.O. (Ms.) No 41/2011/LSGD").
_GO_REF_RE = re.compile(_NUM + r"\s*/\s*(\d{4})\s*/\s*LSGD", re.IGNORECASE)
_SRO_RE = re.compile(r"S\.?\s*R\.?\s*O\.?\s*No\.?\s*" + _NUM + r"\s*/\s*(\d{4})", re.I)
_ANCHOR_RE = re.compile(
    r"Dated\s*,?\s*Thiruvananthapuram\s*,?\s*"
    r"(\d{1,2}\s*(?:st|nd|rd|th)?\s*,?\s*[A-Za-z]{3,9}\s*,?\s*\d{4})",
    re.IGNORECASE,
)
_TITLE = r"Kerala\s+(Panchayat|Municipality)\s+Buildings?\s*(?:\([^)]{0,60}\)\s*)?Rules\s*,?\s*\d{4}"
_TITLE_RE = re.compile(_TITLE, re.IGNORECASE)
_SHORT_TITLE_RE = re.compile(r"may\s*be\s*called\s+the\s+(" + _TITLE + ")", re.I)
_MASTHEAD_RE = re.compile(
    r"KERALA\s+GAZETTE.{0,1500}?Authenticity\s+may\s+be\s+verified\s+through\s*"
    r"https?://compose\.kerala\.gov\.in/?",
    re.IGNORECASE | re.DOTALL,
)
_MASTHEAD_SRO_RE = re.compile(
    r"S\.?\s*R\.?\s*O\.?\s*No\.?\s*"
    + _NUM
    + r"\s*/\s*(\d{4})\s*This\s+is\s+a\s+digitally",
    re.IGNORECASE,
)
_SUPERSESSION_RE = re.compile(r"in\s+super\s*session\s+of", re.IGNORECASE)
_EXERCISE_RE = re.compile(r"In\s+exercise\s+of\s+the\s+powers", re.IGNORECASE)
_PREAMBLE_END_RE = re.compile(r"hereby\s+make", re.IGNORECASE)
# Words that mark a G.O. as a reference to another notification, not this one:
# "issued under [notification] G.O.", "notification issued under G.O.", "vide G.O.".
# (A bare "NOTIFICATION" heading precedes the notification's own G.O.)
_REFERENCE_RE = re.compile(r"(?:under(?:\s+notification)?|vide)\W*$", re.I)

# How far from the anchor the notification's own G.O. may be printed.
_GO_AFTER = 220
_GO_BEFORE = 120
# A notification's preamble starts at most this far before its anchor.
_PREAMBLE_SPAN = 2500


@dataclass
class Notification:
    """One gazette notification inside a document."""

    rulebook: Optional[str] = None  # "kpbr" | "kmbr"
    title: Optional[str] = None
    go_number: Optional[str] = None  # e.g. "54/2025/LSGD"
    notification_date: Optional[str] = None  # e.g. "29th October, 2025"
    sro_number: Optional[str] = None  # e.g. "S.R.O. 1241/2025"
    supersedes: List[str] = field(default_factory=list)


@dataclass
class AmendmentMeta:
    """Summary of every notification in a document (stored per document)."""

    rulebook: Optional[str] = None  # "kpbr", "kmbr" or "kmbr,kpbr"
    title: Optional[str] = None
    go_number: Optional[str] = None  # comma-separated when several
    notification_date: Optional[str] = None
    supersedes: List[str] = field(default_factory=list)
    notifications: List[Notification] = field(default_factory=list)

    @property
    def go_numbers(self) -> List[str]:
        return [n.go_number for n in self.notifications if n.go_number]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _num(raw: str) -> int:
    return int(raw.replace(" ", ""))


def _go(m: "re.Match[str]") -> str:
    return f"{_num(m.group(1))}/{m.group(2)}/LSGD"


def _sro(m: "re.Match[str]") -> str:
    return f"S.R.O. {_num(m.group(1))}/{m.group(2)}"


def _date(raw: str) -> str:
    """``17 th January, 2023`` -> ``17th January, 2023``."""
    out = re.sub(r"(\d)\s+(st|nd|rd|th)\b", r"\1\2", _norm(raw), flags=re.I)
    out = re.sub(r"\s+,", ",", out)
    return out.rstrip(".,")


def _rulebook(title: Optional[str], text: str) -> Optional[str]:
    if title:
        return "kpbr" if "panchayat" in title.lower() else "kmbr"
    if re.search(r"Kerala\s+Panchayat\s+Raj\s+Act", text, re.I):
        return "kpbr"
    if re.search(r"Kerala\s+Municipality\s+Act", text, re.I):
        return "kmbr"
    return None


def _own_go(text: str, anchor: "re.Match[str]") -> Optional["re.Match[str]"]:
    """The G.O. printed beside the anchor that is not a reference to another one."""
    a_start, a_end = anchor.start(), anchor.end()
    lo = max(0, a_start - _GO_BEFORE)
    best: Optional[Tuple[int, "re.Match[str]"]] = None
    for m in _GO_RE.finditer(text, lo, min(len(text), a_end + _GO_AFTER)):
        if _REFERENCE_RE.search(text[max(0, m.start() - 40) : m.start()]):
            continue
        if m.end() <= a_start:
            dist = a_start - m.end()
        elif m.start() >= a_end:
            dist = m.start() - a_end
        else:
            continue
        if best is None or dist < best[0]:
            best = (dist, m)
    return best[1] if best else None


def _supersedes(preamble: str, own: List[str]) -> List[str]:
    sup = _SUPERSESSION_RE.search(preamble)
    if not sup:
        return []
    end = _PREAMBLE_END_RE.search(preamble, sup.end())
    window = preamble[sup.end() : end.start() if end else sup.end() + 600]
    found = [_go(m) for m in _GO_REF_RE.finditer(window)]
    found += [_sro(m) for m in _SRO_RE.finditer(window)]
    return [x for x in dict.fromkeys(found) if x not in own]


def _parse_segment(
    text: str, anchor: Optional["re.Match[str]"], start: int, end: int
) -> Notification:
    seg = text[start:end]
    note = Notification()
    if anchor is not None:
        note.notification_date = _date(anchor.group(1))
        own_go = _own_go(text, anchor)
        note.go_number = _go(own_go) if own_go else None
    masthead_sro = _MASTHEAD_SRO_RE.search(seg)
    if masthead_sro:
        note.sro_number = _sro(masthead_sro)
    clean = _MASTHEAD_RE.sub(" ", seg)
    short = _SHORT_TITLE_RE.search(clean)
    if short:
        note.title = _norm(short.group(1))
    else:
        # No "These Rules may be called ..." clause: the first rule title after
        # the anchor, else anywhere (best effort).
        offset = (anchor.end() - start) if anchor is not None else 0
        title = _TITLE_RE.search(seg, max(0, offset)) or _TITLE_RE.search(seg)
        note.title = _norm(title.group(0)) if title else None
    note.rulebook = _rulebook(note.title, clean)
    own = [x for x in (note.go_number, note.sro_number) if x]
    preamble_end = (anchor.end() - start + _PREAMBLE_SPAN) if anchor else len(seg)
    note.supersedes = _supersedes(_MASTHEAD_RE.sub(" ", seg[:preamble_end]), own)
    return note


def _segments(text: str) -> List[Tuple[Optional["re.Match[str]"], int, int]]:
    """``(anchor, start, end)`` for each notification; one segment when none.

    The 2025 layout prints the G.O. and date as a header, so the notification
    starts at that G.O. The 2019-2023 layout prints them after the preamble, so
    it starts at the last "In exercise of the powers ..." before the anchor.
    Starting any earlier would pull the previous notification's text into this
    one (and deciding the layout first matters: before a header-style
    notification, the last "In exercise" belongs to the previous one).
    """
    anchors = list(_ANCHOR_RE.finditer(text))
    if not anchors:
        return [(None, 0, len(text))]
    starts = []
    for i, a in enumerate(anchors):
        floor = anchors[i - 1].end() if i else 0
        lo = max(floor, a.start() - _PREAMBLE_SPAN)
        own = _own_go(text, a)
        exercise = list(_EXERCISE_RE.finditer(text, lo, a.start()))
        if own is not None and own.end() <= a.start():
            starts.append(max(lo, own.start()))
        elif exercise:
            starts.append(exercise[-1].start())
        else:
            starts.append(max(lo, a.start() - _GO_BEFORE))
    ends = starts[1:] + [len(text)]
    return [(a, s, e) for a, s, e in zip(anchors, starts, ends)]


def _summarise(notes: List[Notification]) -> AmendmentMeta:
    meta = AmendmentMeta(notifications=notes)
    if not notes:
        return meta

    def joined(values: List[Optional[str]], sep: str) -> Optional[str]:
        uniq = [v for v in dict.fromkeys(values) if v]
        return sep.join(uniq) if uniq else None

    books = sorted({n.rulebook for n in notes if n.rulebook})
    meta.rulebook = ",".join(books) if books else None
    meta.title = joined([n.title for n in notes], "; ")
    meta.go_number = joined([n.go_number for n in notes], ", ")
    meta.notification_date = joined([n.notification_date for n in notes], "; ")
    own = set(meta.go_numbers) | {n.sro_number for n in notes if n.sro_number}
    meta.supersedes = [
        s for s in dict.fromkeys(s for n in notes for s in n.supersedes) if s not in own
    ]
    return meta


def parse_notification_text(text: str) -> AmendmentMeta:
    """Metadata of every notification found in ``text``."""
    t = _norm(text)
    if not t:
        return AmendmentMeta()
    notes = [_parse_segment(t, a, s, e) for a, s, e in _segments(t)]
    # Drop anchor hits that carry nothing of a notification (e.g. a signature line).
    kept = [n for n in notes if n.go_number or n.title] or notes[:1]
    return _summarise(kept)


def parse_notification_pdf(
    content: bytes, max_pages: Optional[int] = None
) -> AmendmentMeta:
    """Metadata from the first ``max_pages`` pages (all when None); empty if unreadable."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        pages = reader.pages if max_pages is None else reader.pages[:max_pages]
        text = "\n".join((page.extract_text() or "") for page in pages)
    except Exception:  # noqa: BLE001 - metadata is best-effort
        return AmendmentMeta()
    return parse_notification_text(text)
