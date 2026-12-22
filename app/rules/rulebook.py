"""Sourced Kerala Building Rules values (``app/rules/data/kbr_rules.json``).

The JSON holds every number the symbolic engine uses, each with the gazette
notification and page it was transcribed from. This module only reads it;
the arithmetic lives in :mod:`app.rules.evaluator`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.rules.models import (
    Jurisdiction,
    OccupancyGroup,
    OccupancySubtype,
    RuleSource,
)

DATA_FILE = Path(__file__).resolve().parent / "data" / "kbr_rules.json"


@lru_cache(maxsize=1)
def load_rule_data() -> Dict[str, Any]:
    with DATA_FILE.open(encoding="utf-8") as fh:
        return json.load(fh)


def _num(value: Any) -> Optional[float]:
    return None if value is None else float(value)


@dataclass(frozen=True)
class YardValues:
    average: float
    minimum: float


@dataclass(frozen=True)
class YardRow:
    sl_no: int
    label: str
    priority: int
    front: YardValues
    rear: YardValues
    side: YardValues


@dataclass(frozen=True)
class CoverageFsi:
    """Table 6 limits for one occupancy (and subtype) in one category."""

    coverage: float
    fsi_tiers: List[Optional[float]]  # gazette cells: without fee, then each fee column
    fees_per_sqm: List[int]
    special_note: Optional[str] = None

    @property
    def base_fsi(self) -> Optional[float]:
        return self.fsi_tiers[0] if self.fsi_tiers else None

    @property
    def max_fsi(self) -> Optional[float]:
        values = [v for v in self.fsi_tiers if v is not None]
        return max(values) if values else None

    def fee_for(self, fsi: float) -> Optional[int]:
        """Additional fee per m² (0 = none) at which ``fsi`` is allowed, None if never."""
        for value, fee in zip(self.fsi_tiers, self.fees_per_sqm):
            if value is not None and fsi <= value + 1e-9:
                return fee
        return None


class Rulebook:
    """One rulebook (KPBR or KMBR) as amended."""

    def __init__(self, key: str, raw: Dict[str, Any]) -> None:
        self.key = key
        self.raw = raw
        self.name: str = raw["name"]
        self.abbr: str = raw["abbr"]
        self.as_amended_to: str = raw["as_amended_to"]
        self.documents: Dict[str, Dict[str, Any]] = raw["documents"]
        self.not_applied: List[Dict[str, Any]] = raw.get("not_applied", [])

    # -- provenance ----------------------------------------------------------------
    def source(self, src: Dict[str, Any]) -> RuleSource:
        doc = self.documents[src["doc"]]
        return RuleSource(
            document=doc["title"],
            notification=doc["notification"],
            rule=src["rule"],
            table=src.get("table"),
            pages=list(src.get("pages", [])),
            url=doc["url"],
        )

    def cite(self, src: Dict[str, Any]) -> str:
        """Short citation, e.g. ``KPBR 2019 r.27(2), Table 6 (G.O.(P) No.54/2025/LSGD p.43-44)``."""
        doc = self.documents[src["doc"]]
        pages = src.get("pages") or []
        where = ""
        if pages:
            where = (
                f" p.{pages[0]}" if len(pages) == 1 else f" p.{pages[0]}-{pages[-1]}"
            )
        table = f", Table {src['table']}" if src.get("table") else ""
        rule = src["rule"] if src["rule"].startswith("Schedule") else f"r.{src['rule']}"
        return f"{self.abbr} {rule}{table} ({doc['notification']}{where})"

    @property
    def version(self) -> str:
        return f"{self.abbr} as amended to {self.as_amended_to}"

    # -- Table 6 -------------------------------------------------------------------
    @property
    def categories(self) -> List[str]:
        return list(self.raw["coverage_fsi"]["categories"])

    def coverage_fsi(
        self,
        occupancy: OccupancyGroup,
        subtype: Optional[OccupancySubtype],
        category: str,
    ) -> Optional[CoverageFsi]:
        table = self.raw["coverage_fsi"]
        sub = subtype.value if subtype else None
        rows = [r for r in table["rows"] if r["occupancy"] == occupancy.value]
        row = next((r for r in rows if r.get("subtype") == sub), None)
        if row is None:
            row = next((r for r in rows if "subtype" not in r), None)
        if row is None:
            return None
        base = CoverageFsi(
            coverage=float(row["coverage"][category]),
            fsi_tiers=[_num(v) for v in row["fsi"][category]],
            fees_per_sqm=list(table["fsi_fees_per_sqm"]),
        )
        special = self.special_coverage_fsi(occupancy, subtype)
        if special is None:
            return base
        tiers = list(base.fsi_tiers)
        if special.get("max_fsi") is not None:
            tiers = [base.base_fsi, float(special["max_fsi"])]
        return CoverageFsi(
            coverage=float(special.get("coverage", base.coverage)),
            fsi_tiers=tiers,
            fees_per_sqm=list(table["fsi_fees_per_sqm"])[: len(tiers)],
            special_note=special.get("note"),
        )

    def coverage_fsi_source(self) -> Dict[str, Any]:
        return self.raw["coverage_fsi"]["source"]

    def special_coverage_fsi(
        self, occupancy: OccupancyGroup, subtype: Optional[OccupancySubtype]
    ) -> Optional[Dict[str, Any]]:
        if subtype is None:
            return None
        for spec in self.raw["coverage_fsi"].get("special", []):
            if (
                spec["occupancy"] == occupancy.value
                and spec["subtype"] == subtype.value
            ):
                return spec
        return None

    # -- Table 4 -------------------------------------------------------------------
    def yard_row(
        self,
        occupancy: OccupancyGroup,
        subtype: Optional[OccupancySubtype],
        built_up_sqm: float,
        plot_sqm: float,
    ) -> Optional[YardRow]:
        matches = [
            row
            for row in self.raw["yards"]["rows"]
            if any(
                _matches(cond, occupancy, subtype, built_up_sqm, plot_sqm)
                for cond in row["applies_to"]
            )
        ]
        if not matches:
            return None
        best = max(matches, key=lambda r: (r.get("priority", 0), _specificity(r)))
        return YardRow(
            sl_no=best["sl_no"],
            label=best["label"],
            priority=best.get("priority", 0),
            front=YardValues(**best["front"]),
            rear=YardValues(**best["rear"]),
            side=YardValues(**best["side"]),
        )

    def yards_source(self) -> Dict[str, Any]:
        return self.raw["yards"]["source"]

    @property
    def height_increment(self) -> Dict[str, Any]:
        return self.raw["yards"]["height_increment"]

    def yard_reduction(self, reduction_id: str) -> Dict[str, Any]:
        return next(
            r for r in self.raw["yards"]["reductions"] if r["id"] == reduction_id
        )

    # -- small plots, parking, low risk -------------------------------------------------
    @property
    def small_plots(self) -> Dict[str, Any]:
        return self.raw["small_plots"]

    @property
    def parking(self) -> Dict[str, Any]:
        return self.raw["parking"]

    def parking_row(
        self, occupancy: OccupancyGroup, subtype: Optional[OccupancySubtype]
    ) -> Optional[Dict[str, Any]]:
        rows = [
            r
            for r in self.parking["table10"]["rows"]
            if r["occupancy"] == occupancy.value
        ]
        sub = subtype.value if subtype else None
        row = next((r for r in rows if r.get("subtype") == sub), None)
        return row or next((r for r in rows if "subtype" not in r), None)

    def parking_base_row(self, occupancy: OccupancyGroup) -> Optional[Dict[str, Any]]:
        return next(
            (
                r
                for r in self.parking["table10"]["rows"]
                if r["occupancy"] == occupancy.value and "subtype" not in r
            ),
            None,
        )

    @property
    def low_risk(self) -> Dict[str, Any]:
        return self.raw["low_risk"]

    # -- fees, documents and inspection (app/rules/submission.py) ------------------------
    @property
    def fees(self) -> Dict[str, Any]:
        return self.raw["fees"]

    @property
    def submission(self) -> Dict[str, Any]:
        return self.raw["submission"]

    @property
    def inspection(self) -> Dict[str, Any]:
        return self.raw["inspection"]

    def definition(self, name: str) -> Dict[str, Any]:
        return self.raw["definitions"][name]


def _matches(
    cond: Dict[str, Any],
    occupancy: OccupancyGroup,
    subtype: Optional[OccupancySubtype],
    built_up: float,
    plot: float,
) -> bool:
    if occupancy.value not in cond["occupancies"]:
        return False
    if "subtypes" in cond and (
        subtype is None or subtype.value not in cond["subtypes"]
    ):
        return False
    if "built_up_gt" in cond and not built_up > cond["built_up_gt"]:
        return False
    if "built_up_le" in cond and not built_up <= cond["built_up_le"]:
        return False
    if "built_up_lt" in cond and not built_up < cond["built_up_lt"]:
        return False
    if "plot_le" in cond and not plot <= cond["plot_le"]:
        return False
    return True


def _specificity(row: Dict[str, Any]) -> int:
    """Rows that name a subtype beat general rows (e.g. white-category G1)."""
    return max(1 if "subtypes" in cond else 0 for cond in row["applies_to"])


@lru_cache(maxsize=2)
def _rulebook(key: str) -> Rulebook:
    return Rulebook(key, load_rule_data()["rulebooks"][key])


def rulebook_for(jurisdiction: Jurisdiction) -> Rulebook:
    return _rulebook("kpbr" if jurisdiction == Jurisdiction.PANCHAYAT else "kmbr")
