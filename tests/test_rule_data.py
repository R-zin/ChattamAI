"""Every rule value in app/rules/data/kbr_rules.json is checked against the gazette.

The gazette pages cited by the data are saved as text in
tests/fixtures/gazette_rule_pages.json (scripts/refresh_gazette_fixture.py).
These tests fail when a value, quote or page reference in the data does not
match what the official notification prints, so a rule value cannot be edited
without the page that supports it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

import pytest

from app.rules.models import OccupancyGroup, OccupancySubtype
from app.rules.rulebook import load_rule_data

FIXTURE = Path(__file__).parent / "fixtures" / "gazette_rule_pages.json"
DATA = load_rule_data()
GAZETTE = json.loads(FIXTURE.read_text(encoding="utf-8"))["documents"]
BOOKS = sorted(DATA["rulebooks"])

_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-"})


def _squash(text: str) -> str:
    """Compare text ignoring whitespace (the PDF text wraps lines anywhere)."""
    return re.sub(r"\s+", "", text.translate(_QUOTES))


def _sources(node) -> Iterator[dict]:
    if isinstance(node, dict):
        if "doc" in node and "pages" in node:
            yield node
        for value in node.values():
            yield from _sources(value)
    elif isinstance(node, list):
        for item in node:
            yield from _sources(item)


def _page_text(doc: str, pages: Sequence[int]) -> str:
    return "\n".join(GAZETTE[doc]["pages"][str(p)] for p in pages)


def _tokens(doc: str, pages: Sequence[int]) -> List[str]:
    return _page_text(doc, pages).split()


def _cell(token: str) -> Tuple[bool, Optional[float]]:
    """(is a table cell, value): numbers and "-" (no value) are cells."""
    if token == "-":
        return True, None
    try:
        return True, float(token)
    except ValueError:
        return False, None


def _find_run(tokens: List[str], values: List[Optional[float]], start: int) -> int:
    """Index of the first contiguous run of ``values`` at or after ``start``, or -1."""
    n = len(values)
    for i in range(start, len(tokens) - n + 1):
        cells = [_cell(t) for t in tokens[i : i + n]]
        if all(
            ok
            and (v is None if want is None else v is not None and abs(v - want) < 1e-9)
            for (ok, v), want in zip(cells, values)
        ):
            return i
    return -1


def _all_sources() -> Iterator[Tuple[str, dict]]:
    for key in BOOKS:
        for src in _sources(DATA["rulebooks"][key]):
            yield key, src


# -- provenance ------------------------------------------------------------------------
def test_fixture_covers_every_cited_page_and_document():
    for key, src in _all_sources():
        book = DATA["rulebooks"][key]
        assert src["doc"] in book["documents"], (key, src)
        assert src["doc"] in GAZETTE, f"{src['doc']} missing from the fixture"
        assert GAZETTE[src["doc"]]["url"] == book["documents"][src["doc"]]["url"]
        for page in src["pages"]:
            assert str(page) in GAZETTE[src["doc"]]["pages"], (src["doc"], page)


@pytest.mark.parametrize(
    "key,src",
    [(k, s) for k, s in _all_sources() if "quote" in s],
    ids=lambda v: v if isinstance(v, str) else f"{v['doc']}:{v['rule']}",
)
def test_quotes_appear_on_the_cited_pages(key, src):
    text = _page_text(src["doc"], src["pages"])
    assert _squash(src["quote"]) in _squash(text), (
        f"{key}: quote for {src['rule']} not found on {src['doc']} p.{src['pages']}"
    )


def test_documents_are_official_gazette_or_portal_copies():
    hosts = (
        "https://lsgd.kerala.gov.in/",
        "https://buildingpermit.lsgkerala.gov.in/",
    )
    for key in BOOKS:
        for doc in DATA["rulebooks"][key]["documents"].values():
            assert doc["url"].startswith(hosts), doc["url"]
            assert re.match(
                r"^G\.O\.\((P|Ms\.)\) No\.\d+/\d{4}/LSGD$", doc["notification"]
            )


# -- Table 6 ----------------------------------------------------------------------------
@pytest.mark.parametrize("key", BOOKS)
def test_table6_rows_match_the_gazette(key):
    table = DATA["rulebooks"][key]["coverage_fsi"]
    src = table["source"]
    tokens = _tokens(src["doc"], src["pages"])
    cats = table["categories"]
    cursor = 0
    for row in table["rows"]:
        run = [row["coverage"][c] for c in cats]
        for c in cats:
            run += row["fsi"][c]
        at = _find_run(tokens, run, cursor)
        assert at >= 0, (
            f"{key} Table 6 {row['occupancy']} {row.get('subtype', '')}: {run}"
        )
        cursor = at + len(run)
        for c in cats:
            assert len(row["fsi"][c]) <= len(table["fsi_fees_per_sqm"])


@pytest.mark.parametrize("key", BOOKS)
def test_table6_covers_every_occupancy_group(key):
    rows = DATA["rulebooks"][key]["coverage_fsi"]["rows"]
    assert {r["occupancy"] for r in rows} == {g.value for g in OccupancyGroup}


# -- Table 4 ----------------------------------------------------------------------------
@pytest.mark.parametrize("key", BOOKS)
def test_table4_rows_match_the_gazette(key):
    yards = DATA["rulebooks"][key]["yards"]
    src = yards["source"]
    tokens = _tokens(src["doc"], src["pages"])
    assert [r["sl_no"] for r in yards["rows"]] == list(range(1, len(yards["rows"]) + 1))
    cursor = 0
    for row in yards["rows"]:
        run = [
            row["front"]["average"],
            row["front"]["minimum"],
            row["rear"]["average"],
            row["rear"]["minimum"],
            row["side"]["average"],
            row["side"]["minimum"],
        ]
        at = _find_run(tokens, run, cursor)
        assert at >= 0, f"{key} Table 4 row {row['sl_no']}: {run}"
        # The serial number sits between the previous row's values and these.
        assert str(row["sl_no"]) in tokens[cursor:at], f"{key} row {row['sl_no']}"
        cursor = at + len(run)
        for part in ("front", "rear", "side"):
            assert row[part]["average"] >= row[part]["minimum"]


@pytest.mark.parametrize("key", BOOKS)
def test_table4_conditions_use_known_groups_and_subtypes(key):
    groups = {g.value for g in OccupancyGroup}
    subtypes = {s.value for s in OccupancySubtype}
    for row in DATA["rulebooks"][key]["yards"]["rows"]:
        for cond in row["applies_to"]:
            assert set(cond["occupancies"]) <= groups
            assert set(cond.get("subtypes", [])) <= subtypes


# -- Tables 9 and 10 --------------------------------------------------------------------
def _numbers(text: str) -> List[float]:
    return [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]


@pytest.mark.parametrize("key", BOOKS)
def test_table9_bands_match_the_gazette(key):
    t9 = DATA["rulebooks"][key]["parking"]["table9"]
    page = _squash(_page_text(t9["source"]["doc"], t9["source"]["pages"]))
    previous = 0.0
    for band in t9["bands"]:
        assert _squash(band["text"]) in page, band["text"]
        m = re.search(r"([\d.]+) for every (\d+ )?dwelling unit", band["text"])
        assert m, band["text"]
        per_unit = float(m.group(1)) / float(m.group(2) or 1)
        assert per_unit == band["spaces_per_unit"], band["text"]
        upto = re.findall(r"up to (\d+)", band["text"], flags=re.I)
        if band["upto_sqm"] is None:
            assert not upto
        else:
            assert float(upto[-1]) == band["upto_sqm"] > previous
            previous = band["upto_sqm"]


@pytest.mark.parametrize("key", BOOKS)
def test_table10_rates_match_the_gazette(key):
    t10 = DATA["rulebooks"][key]["parking"]["table10"]
    page = _squash(_page_text(t10["source"]["doc"], t10["source"]["pages"]))
    for row in t10["rows"]:
        assert _squash(row["text"]) in page, row["text"]
        numbers = _numbers(row["text"])
        for field in (
            "sqm_per_space",
            "above_sqm",
            "sqm_per_space_above",
            "exempt_upto_sqm",
        ):
            if field in row:
                assert row[field] in numbers, (row["occupancy"], field)
        if "share_of_a2" in row:
            assert row["share_of_a2"] * 100 in numbers
            assert row["occupancy"] == "A2"


@pytest.mark.parametrize("key", BOOKS)
def test_every_group_has_a_parking_rate_or_is_listed_without_one(key):
    t10 = DATA["rulebooks"][key]["parking"]["table10"]
    rated = {r["occupancy"] for r in t10["rows"]}
    # A1 is covered by Table 9 (apartments).
    assert rated | set(t10["no_rate_for"]) | {"A1"} == {g.value for g in OccupancyGroup}
    assert not rated & set(t10["no_rate_for"])


# -- engine invariants --------------------------------------------------------------------
@pytest.mark.parametrize("key", BOOKS)
def test_versions_and_amendments(key):
    book = DATA["rulebooks"][key]
    assert book["as_amended_to"] == max(d["date"] for d in book["documents"].values())
    for doc_id, doc in book["documents"].items():
        if doc_id.endswith("_2019"):
            continue
        # An amendment either supplies cited values or says why it has none here.
        cited = any(s["doc"] == doc_id for s in _sources(book))
        assert cited or doc.get("effect_here"), doc_id


@pytest.mark.parametrize("key", BOOKS)
def test_low_risk_rows_follow_the_definition(key):
    low = DATA["rulebooks"][key]["low_risk"]
    quote = low["source"]["quote"]
    clauses = re.split(
        r"(?=Group [A-J]\d? occupancy|residential buildings under)", quote
    )
    for row in low["rows"]:
        clause = next(c for c in clauses if f"Group {row['occupancy']} " in c)
        assert f"less than {row['built_up_lt']} square metres" in clause, row
        if "max_storeys" in row:
            assert "limited to two stor" in clause and row["storeys"] in clause


@pytest.mark.parametrize("key", BOOKS)
def test_fee_schedules_match_the_gazette_tables(key):
    fees = DATA["rulebooks"][key]["fees"]
    app, permit = fees["application"], fees["permit"]
    tokens = _tokens(app["source"]["doc"], app["source"]["pages"])
    start = 0
    for row in app["rows"]:  # rows in printed order
        start = _find_run(tokens, row["amounts"], start) + 1
        assert start, row
    doc, pages = permit["source"]["doc"], permit["source"]["pages"]
    tokens = _tokens(doc, pages)
    text = _squash(_page_text(doc, pages))
    bodies = [r["body"] for r in app["rows"]]
    start = 0
    for row in permit["rows"]:
        printed = [r for body in bodies for r in row["rates"][body]]
        found = _find_run(tokens, printed, start)
        assert found >= 0, row
        # The occupancies are printed just before their own rates.
        label = "".join(tokens[start:found])
        assert label.endswith(",".join(row["occupancies"])), (label, row)
        start = found + 1
    for limit in (80, 150, 300):
        assert f"equalto{limit}" in text
    assert permit["slabs_le"] == [80, 150, 300] and app["slabs_le"] == [100, 300]


@pytest.mark.parametrize("key", BOOKS)
def test_every_occupancy_has_exactly_one_permit_rate(key):
    rows = DATA["rulebooks"][key]["fees"]["permit"]["rows"]
    listed = [o for r in rows for o in r["occupancies"]]
    assert sorted(listed) == sorted(o.value for o in OccupancyGroup)


@pytest.mark.parametrize("key", BOOKS)
def test_submission_thresholds_follow_their_quotes(key):
    book = DATA["rulebooks"][key]
    fire = book["submission"]["fire"]
    assert (
        f"exceeding {fire['noc_area_gt']} square metres"
        in (fire["noc_source"]["quote"])
    )
    assert f"exceeding {fire['noc_height_gt']} m" in fire["noc_source"]["quote"]
    declared = fire["declaration_source"]["quote"]
    assert f"exceeding {fire['declaration_area_gt']} sqm" in declared
    assert f"below {fire['declaration_area_lt']} sqm" in declared
    for occupancy in fire["listed_occupancies"]:
        assert re.search(rf"\b{occupancy}\b", declared), occupancy
    insp = book["inspection"]
    medium = insp["medium_risk"]
    assert f"not more than {medium['built_up_le']} sq.m" in medium["source"]["quote"]
    if "max_excavation_m" in insp:
        assert (
            f"more than {insp['max_excavation_m']} metres"
            in (insp["excavation"]["source"]["quote"])
        )
    assert insp["steps"] or insp["gap"]  # a missing procedure is stated, not hidden


def test_rulebooks_differ_where_the_gazettes_differ():
    kp = DATA["rulebooks"]["kpbr"]["coverage_fsi"]
    km = DATA["rulebooks"]["kmbr"]["coverage_fsi"]
    assert kp["categories"] == ["I", "II"]
    assert km["categories"] == ["all"]
    assert kp["fsi_fees_per_sqm"] == [0, 5000]
    assert km["fsi_fees_per_sqm"] == [0, 5000, 7500]


def test_fixture_hashes_are_recorded():
    for doc in GAZETTE.values():
        assert re.fullmatch(r"[0-9a-f]{64}", doc["sha256"])
