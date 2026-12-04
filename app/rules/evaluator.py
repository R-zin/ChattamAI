"""Deterministic KPBR / KMBR checks driven by the sourced rule data.

Checks: coverage and FSI (Rule 27, Table 6), front/rear/side yards with their
minimum and average values (Rule 26, Table 4), off-street car parking (Rule 29,
Tables 9-10) and the small-plot limits (Rule 50). Every limit comes from
``app/rules/data/kbr_rules.json`` and is reported with its gazette source.

Unknown facts are never guessed. A discrete unknown (panchayat category,
occupancy subtype) is evaluated for every value it can take; a continuous one
is bounded (total floor area never exceeds built-up area, an average yard is
never below the narrowest distance). A check is ``pass`` or ``fail`` only when
every possibility agrees, and ``needs_input`` (naming the missing fact) otherwise.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Sequence, Tuple

from app.rules.models import (
    SUBTYPES,
    YARD_FIELDS,
    ComplianceEvaluation,
    OccupancyGroup,
    OccupancySubtype,
    PlanFacts,
    RuleCheck,
    RuleSource,
    RuleViolation,
)
from app.rules.rulebook import Rulebook, YardValues, rulebook_for

EPS = 1e-9

NOT_CHECKED = [
    "Distance from the street boundary (Rule 23, Table 3)",
    "Building height against street width (Rule 24)",
    "Access width (Rule 28, Tables 7-8A)",
    "Two-wheeler parking and loading / unloading space (Rule 29(5), 29(7))",
    "Buildings with more than one occupancy, and groups of buildings on one plot",
    "Special FSI for EWS/LIG housing (Rule 27(2)(ii)) and commercial, TOD or CBD zones (Rule 27(2)(viii))",
    "Master plan, town planning scheme and security-zone restrictions",
]

FACT_LABELS = {
    "panchayat_category": "panchayat category (I or II)",
    "occupancy_subtype": "occupancy sub-type",
    "occupancy": "occupancy group",
    "total_floor_area_sqm": "total floor area",
    "dwelling_units": "number of dwelling units",
    "dwelling_unit_floor_areas_sqm": "floor area of each dwelling unit",
    "yards_without_openings": "which side/rear walls have no openings",
    "adjoining_owner_consent": "written consent of the adjoining owner",
    "front_setback_avg_m": "average front yard width",
    "rear_setback_avg_m": "average rear yard width",
    "side_setback_1_avg_m": "average width of side yard 1",
    "side_setback_2_avg_m": "average width of side yard 2",
}

SUBTYPE_LABELS = {
    OccupancySubtype.SCHOOL: "school up to higher secondary",
    OccupancySubtype.HIGHER_EDUCATION: "higher education",
    OccupancySubtype.ASSEMBLY_HALL: "wedding / community / exhibition hall, auditorium",
    OccupancySubtype.OTHER_ASSEMBLY: "other assembly building",
    OccupancySubtype.WORSHIP: "place of worship",
    OccupancySubtype.IT_PARK: "IT park",
    OccupancySubtype.PCB_WHITE_CATEGORY: "Pollution Control Board white category",
    OccupancySubtype.OTHER_INDUSTRY: "not white category",
    OccupancySubtype.LIVESTOCK_BIRDS: "farm for birds",
    OccupancySubtype.LIVESTOCK_ANIMALS: "farm for animals",
    OccupancySubtype.HOSTEL: "hostel",
    OccupancySubtype.HOSTEL_REDUCED: "hostel with school/college, elderly home, seminary or orphanage",
}

YARDS = (
    ("front", "Front Setback", "front_yard"),
    ("rear", "Rear Setback", "rear_yard"),
    ("side_1", "Side Setback 1", "side_yard_1"),
    ("side_2", "Side Setback 2", "side_yard_2"),
)


@dataclass(frozen=True)
class Scenario:
    category: str  # "I", "II" (KPBR) or "all" (KMBR)
    subtype: Optional[OccupancySubtype]


@dataclass
class Outcome:
    status: str  # pass | fail | needs_input | not_applicable
    actual: Optional[float] = None
    required: Optional[float] = None
    detail: str = ""
    missing: Tuple[str, ...] = ()
    notes: Tuple[str, ...] = ()
    applied: Tuple[str, ...] = ()
    sources: Tuple[dict, ...] = ()
    # Optional split of ``detail``: what the plan has (the same in every case)
    # and the limit that applies (which may differ between cases).
    basis: str = ""
    limit_text: str = ""


def _outcome(status: str, basis: str, limit_text: str, **kw) -> Outcome:
    return Outcome(
        status,
        detail=f"{basis} {limit_text}".strip(),
        basis=basis,
        limit_text=limit_text,
        **kw,
    )


@dataclass
class _Check:
    id: str
    parameter: str
    comparison: str
    unit: str
    clause: str
    main_source: dict
    outcomes: List[Tuple[Scenario, Outcome]] = field(default_factory=list)


def _fmt(value: float) -> str:
    return f"{value:g}"


def _ceil(value: float) -> int:
    return int(math.ceil(value - EPS))


# -- scenarios -----------------------------------------------------------------------
def _scenarios(facts: PlanFacts, rb: Rulebook) -> Tuple[List[Scenario], List[str]]:
    unknown: List[str] = []
    if rb.categories == ["all"]:
        categories = ["all"]
    elif facts.panchayat_category is not None:
        categories = [facts.panchayat_category.value]
    else:
        categories = list(rb.categories)
        unknown.append("panchayat_category")
    enumerated, _declared = SUBTYPES.get(facts.occupancy, ((), ()))
    subtypes: List[Optional[OccupancySubtype]]
    if facts.occupancy_subtype is not None:
        subtypes = [facts.occupancy_subtype]
    elif enumerated:
        subtypes = list(enumerated)
        unknown.append("occupancy_subtype")
    else:
        subtypes = [None]
    return [Scenario(c, s) for c in categories for s in subtypes], unknown


def _describe(sc: Scenario, varying: Sequence[str]) -> str:
    parts = []
    if "panchayat_category" in varying:
        parts.append(f"Category {sc.category} panchayat")
    if "occupancy_subtype" in varying and sc.subtype is not None:
        parts.append(SUBTYPE_LABELS.get(sc.subtype, sc.subtype.value))
    return ", ".join(parts) or "this case"


def _shortfall(outcome: Outcome, comparison: str) -> float:
    if outcome.actual is None or outcome.required is None:
        return math.inf
    if comparison == "max":
        return outcome.actual - outcome.required
    return outcome.required - outcome.actual


def _merge(
    outcomes: List[Tuple[Scenario, Outcome]], comparison: str = "max"
) -> Tuple[Outcome, List[str]]:
    """Collapse per-scenario outcomes into one, and name the facts that decide it."""
    if len(outcomes) == 1:
        return outcomes[0][1], []
    key = [(o.status, o.required) for _, o in outcomes]
    varying: List[str] = []
    if len({sc.category for sc, _ in outcomes}) > 1 and _differs(
        outcomes, "subtype", key
    ):
        varying.append("panchayat_category")
    if len({sc.subtype for sc, _ in outcomes}) > 1 and _differs(
        outcomes, "category", key
    ):
        varying.append("occupancy_subtype")
    statuses = {o.status for _, o in outcomes}
    first = outcomes[0][1]

    def union(attr: str) -> tuple:
        return _unique(x for _, o in outcomes for x in getattr(o, attr))

    if len(set(key)) == 1:
        return replace(first, notes=union("notes"), sources=union("sources")), []
    bases = {o.basis for _, o in outcomes}
    if len(bases) == 1 and first.basis:
        per_case = (
            first.basis
            + " "
            + "; ".join(
                f"{_describe(sc, varying)}: {_lower_first(o.limit_text.rstrip('.'))}"
                for sc, o in outcomes
            )
            + "."
        )
    else:
        per_case = "; ".join(
            f"{_describe(sc, varying)}: {o.detail}" for sc, o in outcomes
        )
    if len(statuses) == 1 and statuses != {"needs_input"}:
        # Same verdict whatever the unknown is; only the limit differs. A fail
        # reports the case with the smallest shortfall (the most lenient limit),
        # so the violation's limit and deficit hold whichever case applies.
        shown = first
        if first.status == "fail":
            shown = min(
                (o for _, o in outcomes), key=lambda o: _shortfall(o, comparison)
            )
        return (
            Outcome(
                status=first.status,
                actual=shown.actual,
                required=shown.required if first.status == "fail" else None,
                detail=per_case,
                notes=union("notes"),
                applied=union("applied"),
                sources=union("sources"),
            ),
            [],
        )
    return (
        Outcome(
            status="needs_input",
            actual=first.actual,
            required=None,
            detail=per_case,
            missing=tuple(dict.fromkeys(list(varying) + list(union("missing")))),
            notes=union("notes"),
            sources=union("sources"),
        ),
        varying,
    )


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def _unique(items) -> tuple:
    """De-duplicate, keeping order (items may be dicts)."""
    seen, out = set(), []
    for item in items:
        k = json.dumps(item, sort_keys=True) if isinstance(item, dict) else item
        if k not in seen:
            seen.add(k)
            out.append(item)
    return tuple(out)


def _differs(outcomes, group_attr: str, key) -> bool:
    groups: Dict[object, set] = {}
    for (sc, _), k in zip(outcomes, key):
        groups.setdefault(getattr(sc, group_attr), set()).add(k)
    return any(len(v) > 1 for v in groups.values())


# -- coverage and FSI ------------------------------------------------------------------
def _coverage(
    facts: PlanFacts, rb: Rulebook, sc: Scenario, small_plot: bool
) -> Outcome:
    pct = facts.ground_coverage_sqm / facts.plot_area_sqm * 100
    actual = round(pct, 2)
    if small_plot:
        return Outcome(
            "not_applicable",
            actual=actual,
            detail="Coverage does not apply to buildings on small plots (Rule 50(3)).",
        )
    limits = rb.coverage_fsi(facts.occupancy, sc.subtype, sc.category)
    if limits is None:
        return Outcome(
            "needs_input",
            actual=actual,
            missing=("occupancy",),
            detail=f"Table 6 has no row for Group {facts.occupancy.value}.",
        )
    special = rb.special_coverage_fsi(facts.occupancy, sc.subtype)
    ok = pct <= limits.coverage + EPS
    return _outcome(
        "pass" if ok else "fail",
        f"Covered area {_fmt(facts.ground_coverage_sqm)} m² is {actual:.2f} % of the plot.",
        f"The limit is {_fmt(limits.coverage)} %.",
        actual=actual,
        required=limits.coverage,
        sources=(special["source"],) if special and "coverage" in special else (),
    )


def _fsi(facts: PlanFacts, rb: Rulebook, sc: Scenario, small_plot: bool) -> Outcome:
    tfa = facts.total_floor_area_sqm
    area = tfa if tfa is not None else facts.built_up_area_sqm
    fsi = area / facts.plot_area_sqm
    actual = round(fsi, 2)
    if small_plot:
        return Outcome(
            "not_applicable",
            actual=actual,
            detail="FSI does not apply to buildings on small plots (Rule 50(3)).",
        )
    limits = rb.coverage_fsi(facts.occupancy, sc.subtype, sc.category)
    if limits is None:
        return Outcome(
            "needs_input",
            actual=actual,
            missing=("occupancy",),
            detail=f"Table 6 has no row for Group {facts.occupancy.value}.",
        )
    if limits.max_fsi is None:
        return Outcome(
            "not_applicable",
            actual=actual,
            detail=f"Table 6 sets no FSI limit for Group {facts.occupancy.value}.",
        )
    special = rb.special_coverage_fsi(facts.occupancy, sc.subtype)
    sources = (special["source"],) if special and "max_fsi" in special else ()
    notes: List[str] = [limits.special_note] if limits.special_note else []
    limit_txt = _limit_text(limits)
    if tfa is not None:
        if fsi <= limits.max_fsi + EPS:
            fee = limits.fee_for(fsi)
            if fee:
                notes.append(
                    f"FSI {actual} is above {_fmt(limits.base_fsi or 0)}: the extra floor area "
                    f"needs the additional fee of Rs {fee} per m² (Table 6)."
                )
            return _outcome(
                "pass",
                f"FSI {actual} (total floor area / plot area).",
                f"{limit_txt}.",
                actual=actual,
                required=limits.max_fsi,
                notes=tuple(notes),
                sources=sources,
            )
        return _outcome(
            "fail",
            f"FSI {actual} (total floor area / plot area).",
            f"{limit_txt}; it exceeds the maximum even with the additional fee.",
            actual=actual,
            required=limits.max_fsi,
            sources=sources,
        )
    if fsi <= limits.max_fsi + EPS:
        if limits.base_fsi is not None and fsi > limits.base_fsi + EPS:
            notes.append(
                f"Built-up area gives FSI {actual}, above {_fmt(limits.base_fsi)}: the extra area "
                "may need the additional fee (Table 6). Give the total floor area to confirm."
            )
        return _outcome(
            "pass",
            f"Total floor area not given; with the built-up area the FSI is at most {actual}.",
            f"{limit_txt}.",
            actual=actual,
            required=limits.max_fsi,
            notes=tuple(notes),
            sources=sources,
        )
    return _outcome(
        "needs_input",
        f"FSI is total floor area / plot area; the built-up area gives {actual}, but the "
        "total floor area (built-up area less porches, parking, half of open verandahs "
        "and the like) may be lower.",
        f"{limit_txt}.",
        actual=actual,
        required=limits.max_fsi,
        missing=("total_floor_area_sqm",),
        sources=sources,
    )


def _limit_text(limits) -> str:
    base, top = limits.base_fsi, limits.max_fsi
    if base is None or top is None or abs(top - base) < EPS:
        return f"The maximum is {_fmt(top if top is not None else 0)}"
    return f"The limit is {_fmt(base)} without fee, {_fmt(top)} with the additional fee"


# -- yards -------------------------------------------------------------------------------
def _required_yard(values: YardValues, height: float, inc: dict) -> Tuple[float, float]:
    add = 0.0
    if height > inc["above_height_m"] + EPS:
        steps = math.ceil((height - inc["above_height_m"]) / inc["per_height_m"] - EPS)
        add = steps * inc["add_m"]
        add = min(add, max(0.0, inc["until_minimum_m"] - values.minimum))
    return round(values.minimum + add, 2), round(values.average + add, 2)


def _yards(facts: PlanFacts, rb: Rulebook, sc: Scenario) -> Dict[str, Outcome]:
    bua, plot, height = (
        facts.built_up_area_sqm,
        facts.plot_area_sqm,
        facts.building_height_m,
    )
    row = rb.yard_row(facts.occupancy, sc.subtype, bua, plot)
    if row is None:
        msg = (
            f"Table 4 has no row for Group {facts.occupancy.value} with a built-up area of "
            f"{_fmt(bua)} m²; the group the building most nearly resembles applies "
            "(Rule 25(1), Note (i))."
        )
        return {
            name: Outcome(
                "needs_input",
                actual=getattr(facts, YARD_FIELDS[name][0]),
                missing=("occupancy",),
                detail=msg,
            )
            for name, _, _ in YARDS
        }
    inc = rb.height_increment
    inc_sources = (inc["source"],) if height > inc["above_height_m"] + EPS else ()
    row_txt = f"Table 4 row {row.sl_no}"
    row_note = (f"Table 4 row {row.sl_no}: {row.label}.",)
    out: Dict[str, Outcome] = {}
    short: Dict[str, Tuple[float, float, str]] = {}
    for name, _, _ in YARDS:
        values = (
            row.front if name == "front" else row.rear if name == "rear" else row.side
        )
        req_min, req_avg = _required_yard(values, height, inc)
        a_min = getattr(facts, YARD_FIELDS[name][0])
        a_avg = getattr(facts, YARD_FIELDS[name][1])
        need = f"minimum {_fmt(req_min)} m, average {_fmt(req_avg)} m ({row_txt}"
        need += f", raised for {_fmt(height)} m height)" if inc_sources else ")"
        if a_min + EPS < req_min:
            short[name] = (
                a_min,
                req_min,
                f"narrowest distance {_fmt(a_min)} m is below the {need}",
            )
        elif a_avg is not None and a_avg + EPS < req_avg:
            short[name] = (
                a_avg,
                req_avg,
                f"average width {_fmt(a_avg)} m is below the {need}",
            )
        elif a_avg is not None or a_min + EPS >= req_avg:
            shown = a_avg if a_avg is not None else a_min
            out[name] = Outcome(
                "pass",
                actual=a_min,
                required=req_min,
                detail=f"Narrowest {_fmt(a_min)} m, average {'≥ ' if a_avg is None else ''}{_fmt(shown)} m; {need}.",
                sources=inc_sources,
            )
        else:
            out[name] = Outcome(
                "needs_input",
                actual=a_min,
                required=req_min,
                missing=(YARD_FIELDS[name][1],),
                detail=(
                    f"Narrowest distance {_fmt(a_min)} m meets the minimum; the average width "
                    f"must also be at least {_fmt(req_avg)} m. {need[0].upper() + need[1:]}."
                ),
                sources=inc_sources,
            )
    _apply_reductions(facts, rb, row.sl_no, short, out, inc_sources)
    return {name: replace(o, notes=o.notes + row_note) for name, o in out.items()}


def _apply_reductions(facts, rb, sl_no, short, out, inc_sources) -> None:
    red1 = rb.yard_reduction("no_opening_0_5m")
    red2 = rb.yard_reduction("abut_with_consent")
    height, bua = facts.building_height_m, facts.built_up_area_sqm
    elig1 = sl_no in red1["rows"] and height <= red1["max_height_m"] + EPS
    elig2 = (
        facts.occupancy.value in red2["occupancies"]
        and bua <= red2["built_up_le"] + EPS
        and height <= red2["max_height_m"] + EPS
    )
    candidates: Dict[str, dict] = {}
    for name in ("rear", "side_1", "side_2"):
        if name not in short:
            continue
        a_min = getattr(facts, YARD_FIELDS[name][0])
        if elig1 and a_min + EPS >= red1["reduced_to_m"]:
            candidates[name] = red1
        elif elig2:
            candidates[name] = red2
    # Only one side yard may be reduced (the rear yard as well).
    sides = [s for s in ("side_1", "side_2") if s in candidates]
    blocked = None
    if len(sides) == 2:
        keep = min(sides, key=lambda s: getattr(facts, YARD_FIELDS[s][0]))
        blocked = sides[1] if keep == sides[0] else sides[0]
        candidates.pop(blocked)
    for name, (actual, required, why) in short.items():
        red = candidates.get(name)
        a_min = getattr(facts, YARD_FIELDS[name][0])
        if red is None:
            extra = (
                " Only one side yard may be reduced under Rule 26(4)."
                if name == blocked
                else ""
            )
            out[name] = Outcome(
                "fail",
                actual=actual,
                required=required,
                detail=f"The {why}.{extra}",
                sources=inc_sources,
            )
            continue
        cite = f"{rb.abbr} r.{red['source']['rule']}"
        limit = (
            "0.5 m"
            if red["id"] == "no_opening_0_5m"
            else "less than 0.5 m (or abut the boundary)"
        )
        base_detail = f"The {why}. {cite} allows it to be reduced to {limit} if there is {red['condition']}."
        sources = inc_sources + (red["source"],)
        openings = facts.yards_without_openings
        if openings is None:
            out[name] = Outcome(
                "needs_input",
                actual=actual,
                required=required,
                missing=("yards_without_openings",),
                detail=base_detail,
                sources=sources,
            )
            continue
        if name not in openings:
            out[name] = Outcome(
                "fail",
                actual=actual,
                required=required,
                detail=base_detail + " The plan has an opening on this side.",
                sources=sources,
            )
            continue
        if (
            red["id"] == "abut_with_consent"
            and facts.adjoining_owner_consent is not True
        ):
            status = "fail" if facts.adjoining_owner_consent is False else "needs_input"
            out[name] = Outcome(
                status,
                actual=actual,
                required=required,
                missing=("adjoining_owner_consent",) if status == "needs_input" else (),
                detail=base_detail,
                sources=sources,
            )
            continue
        label = name.replace("_", " ")
        out[name] = Outcome(
            "pass",
            actual=a_min,
            required=red["reduced_to_m"],
            detail=f"Reduced {label} yard of {_fmt(a_min)} m allowed: no opening on this side ({cite}).",
            applied=(
                f"{cite}: {label} yard reduced to {_fmt(a_min)} m ({red['condition']})",
            ),
            sources=sources,
        )


# -- parking -------------------------------------------------------------------------------
def _table10_spaces(row: dict, area: float) -> float:
    if area <= row.get("exempt_upto_sqm", -1) + EPS:
        return 0.0
    above = row.get("above_sqm")
    if above is not None and area > above:
        return (
            above / row["sqm_per_space"] + (area - above) / row["sqm_per_space_above"]
        )
    return area / row["sqm_per_space"]


def _table10_required(
    rb: Rulebook, row: dict, area: float, occupancy: OccupancyGroup
) -> int:
    if "share_of_a2" in row:
        base = rb.parking_base_row(occupancy)
        return _ceil(_ceil(_table10_spaces(base, area)) * row["share_of_a2"])
    return _ceil(_table10_spaces(row, area))


def _parking(facts: PlanFacts, rb: Rulebook, sc: Scenario, small_plot: bool) -> Outcome:
    provided = facts.parking_slots_provided
    if small_plot:
        return Outcome(
            "not_applicable",
            actual=provided,
            detail="Off-street parking does not apply to buildings on small plots (Rule 50(3)).",
        )
    pk = rb.parking
    if facts.occupancy == OccupancyGroup.A1_RESIDENTIAL:
        return _apartment_parking(facts, rb, pk)
    row = rb.parking_row(facts.occupancy, sc.subtype)
    if row is None:
        return Outcome(
            "not_applicable",
            actual=provided,
            detail=f"Table 10 sets no car parking rate for Group {facts.occupancy.value}.",
        )
    tfa = facts.total_floor_area_sqm
    area = tfa if tfa is not None else facts.built_up_area_sqm
    required = _table10_required(rb, row, area, facts.occupancy)
    if required == 0:
        return Outcome(
            "not_applicable",
            actual=provided,
            required=0,
            detail=f"No car parking is required for {_fmt(area)} m² (Table 10).",
        )
    basis = "total floor area" if tfa is not None else "built-up area"
    detail = f"{required} space(s) required for {_fmt(area)} m² {basis}; {provided} provided."
    if provided >= required:
        if tfa is None:
            detail += " (Total floor area not given; the built-up area gives the upper bound.)"
        return Outcome("pass", actual=provided, required=required, detail=detail)
    if tfa is not None:
        return Outcome("fail", actual=provided, required=required, detail=detail)
    return Outcome(
        "needs_input",
        actual=provided,
        required=required,
        missing=("total_floor_area_sqm",),
        detail=(
            f"Parking is calculated on total floor area (Rule 29(3)). With the built-up area "
            f"{required} space(s) would be needed and {provided} are provided; the total floor "
            "area may need fewer."
        ),
    )


def _apartment_parking(facts: PlanFacts, rb: Rulebook, pk: dict) -> Outcome:
    provided = facts.parking_slots_provided
    units = facts.dwelling_units
    apartment_min = rb.definition("apartment")["min_dwelling_units"]
    if units is None and facts.dwelling_unit_floor_areas_sqm is not None:
        units = len(facts.dwelling_unit_floor_areas_sqm)
    if units is None:
        return Outcome(
            "needs_input",
            actual=provided,
            missing=("dwelling_units",),
            detail=(
                "Table 9 sets parking only for apartments (more than two dwelling units, "
                "Rule 2(1)(g)); give the number of dwelling units."
            ),
            sources=(rb.definition("apartment")["source"],),
        )
    if units < apartment_min:
        return Outcome(
            "not_applicable",
            actual=provided,
            detail=(
                f"{units} dwelling unit(s) is not an apartment (Rule 2(1)(g)); Table 9 sets "
                "car parking only for apartments / flats."
            ),
            sources=(rb.definition("apartment")["source"],),
        )
    bands = pk["table9"]["bands"]
    visitors = pk["visitors"]["fraction"]
    sources = (pk["visitors"]["source"], pk["rounding"]["source"])

    def total(spaces: float) -> int:
        mandatory = _ceil(spaces)
        return mandatory + _ceil(mandatory * visitors)

    areas = facts.dwelling_unit_floor_areas_sqm
    if areas is not None:
        spaces = sum(_band(bands, a) for a in areas)
        required = total(spaces)
        detail = (
            f"{required} space(s) required for {units} dwelling units (Table 9, plus "
            f"{int(visitors * 100)} % for visitors, Rule 29(6)); {provided} provided."
        )
        return Outcome(
            "pass" if provided >= required else "fail",
            actual=provided,
            required=required,
            detail=detail,
            sources=sources,
        )
    rates = [b["spaces_per_unit"] for b in bands]
    low, high = total(min(rates) * units), total(max(rates) * units)
    if provided >= high:
        return Outcome(
            "pass",
            actual=provided,
            required=high,
            sources=sources,
            detail=f"{provided} spaces cover the most Table 9 can require for {units} units ({high}).",
        )
    if provided < low:
        return Outcome(
            "fail",
            actual=provided,
            required=low,
            sources=sources,
            detail=f"{units} dwelling units need at least {low} spaces (Table 9 and Rule 29(6)); {provided} provided.",
        )
    return Outcome(
        "needs_input",
        actual=provided,
        sources=sources,
        missing=("dwelling_unit_floor_areas_sqm",),
        detail=(
            f"{units} dwelling units need between {low} and {high} spaces depending on each "
            f"unit's floor area (Table 9); {provided} provided."
        ),
    )


def _band(bands: List[dict], area: float) -> float:
    for band in bands:
        if band["upto_sqm"] is None or area <= band["upto_sqm"] + EPS:
            return float(band["spaces_per_unit"])
    return float(bands[-1]["spaces_per_unit"])


# -- assembly --------------------------------------------------------------------------------
def _to_check(c: _Check, rb: Rulebook) -> Tuple[RuleCheck, List[str], Outcome]:
    merged, _ = _merge(c.outcomes, c.comparison)
    srcs = [c.main_source] + [s for s in merged.sources if s is not c.main_source]
    unique: Dict[str, RuleSource] = {}
    for s in srcs:
        rs = rb.source(s)
        unique.setdefault(f"{rs.notification}|{rs.rule}|{rs.table}", rs)
    check = RuleCheck(
        id=c.id,
        parameter=c.parameter,
        status=merged.status,  # type: ignore[arg-type]
        actual_value=merged.actual,
        required_value=merged.required,
        comparison=c.comparison,  # type: ignore[arg-type]
        unit=c.unit,
        rule_reference=rb.cite(c.main_source),
        detail=merged.detail,
        missing_facts=list(merged.missing),
        notes=list(merged.notes),
        sources=list(unique.values()),
    )
    return check, list(merged.applied), merged


def _violation(
    check: RuleCheck, clause: str, page: Optional[int], concession: Optional[str]
) -> RuleViolation:
    actual = float(check.actual_value or 0)
    required = float(check.required_value or 0)
    deficit = round(
        actual - required if check.comparison == "max" else required - actual, 2
    )
    if check.id.endswith("_yard") or check.id.startswith("side_yard"):
        severity = "high" if deficit >= 0.5 else "medium"
    elif check.id == "parking":
        severity = "medium"
    else:
        severity = "high"
    return RuleViolation(
        rule_reference=check.rule_reference,
        parameter=check.parameter,
        severity=severity,
        actual_value=actual,
        required_value=required,
        unit=check.unit,
        deficit=deficit,
        description=check.detail,
        statutory_clause=clause,
        concession_applied=concession,
        page_number=page,
    )


def _consistent(values: List[Optional[float]]) -> Optional[float]:
    return values[0] if values and len(set(values)) == 1 else None


def evaluate_plan_facts(facts: PlanFacts) -> ComplianceEvaluation:
    """Run every modelled KPBR / KMBR check on the plan facts."""
    rb = rulebook_for(facts.jurisdiction)
    scenarios, _unknown = _scenarios(facts, rb)
    sp = rb.small_plots
    small_plot = (
        facts.occupancy.value in sp["occupancies"]
        and facts.plot_area_sqm <= sp["max_plot_sqm"] + EPS
    )
    t6 = rb.coverage_fsi_source()
    yards_src = rb.yards_source()
    pk = rb.parking
    parking_src = (
        pk["table9"]["source"]
        if facts.occupancy == OccupancyGroup.A1_RESIDENTIAL
        else pk["table10"]["source"]
    )

    coverage = _Check(
        "coverage",
        "Ground Coverage",
        "max",
        "%",
        "Table 6: Coverage and Floor Space Index",
        t6,
    )
    fsi = _Check(
        "fsi",
        "Floor Space Index (FAR/FSI)",
        "max",
        "ratio",
        "Table 6: Coverage and Floor Space Index",
        t6,
    )
    yard_checks = {
        name: _Check(
            cid, label, "min", "m", "Table 4: Minimum and average yards", yards_src
        )
        for name, label, cid in YARDS
    }
    parking = _Check(
        "parking",
        "Car Parking Slots",
        "min",
        "slots",
        "Tables 9-10: Off-street parking",
        parking_src,
    )
    fsi_limits: List[Tuple[Optional[float], Optional[float]]] = []
    for sc in scenarios:
        coverage.outcomes.append((sc, _coverage(facts, rb, sc, small_plot)))
        fsi.outcomes.append((sc, _fsi(facts, rb, sc, small_plot)))
        for name, outcome in _yards(facts, rb, sc).items():
            yard_checks[name].outcomes.append((sc, outcome))
        parking.outcomes.append((sc, _parking(facts, rb, sc, small_plot)))
        limits = (
            None
            if small_plot
            else rb.coverage_fsi(facts.occupancy, sc.subtype, sc.category)
        )
        fsi_limits.append((limits.base_fsi, limits.max_fsi) if limits else (None, None))

    pending: List[_Check] = [coverage, fsi, *yard_checks.values(), parking]
    if small_plot:
        floors_src, height_src = sp["sources"][1], sp["sources"][1]
        n, h = facts.number_of_floors, facts.building_height_m
        floors = _Check(
            "small_plot_floors",
            "Number of Floors (small plot)",
            "max",
            "floors",
            "Rule 50(2): small plots",
            floors_src,
        )
        floors.outcomes.append(
            (
                scenarios[0],
                Outcome(
                    "pass" if n <= sp["max_floors"] else "fail",
                    actual=n,
                    required=sp["max_floors"],
                    detail=f"{n} floor(s); small plots allow {sp['max_floors']} floors and a stair room.",
                ),
            )
        )
        height = _Check(
            "small_plot_height",
            "Building Height (small plot)",
            "max",
            "m",
            "Rule 50(2): small plots",
            height_src,
        )
        height.outcomes.append(
            (
                scenarios[0],
                Outcome(
                    "pass" if h <= sp["max_height_m"] + EPS else "fail",
                    actual=h,
                    required=sp["max_height_m"],
                    detail=f"{_fmt(h)} m; small plots allow {_fmt(sp['max_height_m'])} m excluding the stair room.",
                ),
            )
        )
        pending += [floors, height]

    checks: List[RuleCheck] = []
    violations: List[RuleViolation] = []
    applied: List[str] = []
    merged_by_id: Dict[str, Outcome] = {}
    for c in pending:
        check, used, merged = _to_check(c, rb)
        merged_by_id[c.id] = merged
        checks.append(check)
        applied.extend(used)
        if check.status == "fail":
            concession = "Small plots (Rule 50)" if small_plot else None
            violations.append(
                _violation(check, c.clause, facts.source_pdf_page, concession)
            )

    eligible: List[str] = []
    if small_plot:
        eligible.append(
            f"Small plot ({rb.abbr} r.50): plot up to {_fmt(sp['max_plot_sqm'])} m²; coverage, FSI "
            f"and off-street parking do not apply; up to {sp['max_floors']} floors and "
            f"{_fmt(sp['max_height_m'])} m"
        )
        applied.append(
            f"{rb.abbr} r.50(3): coverage, FSI and off-street parking do not apply (small plot)"
        )
    for row in rb.low_risk["rows"]:
        if row["occupancy"] != facts.occupancy.value:
            continue
        if facts.built_up_area_sqm >= row["built_up_lt"]:
            continue
        if "max_storeys" in row and facts.number_of_floors > row["max_storeys"]:
            continue
        subtype = facts.occupancy_subtype
        if (
            "subtypes" in row
            and subtype is not None
            and subtype.value not in row["subtypes"]
        ):
            continue
        storeys = (
            f", up to {row['max_storeys']} storeys ({row['storeys']})"
            if "max_storeys" in row
            else ""
        )
        condition = f" if it is {row['condition']}" if "condition" in row else ""
        eligible.append(
            f"Low-risk building ({rb.abbr} r.2(1)(bna)){condition}: Group {row['occupancy']} "
            f"under {_fmt(row['built_up_lt'])} m²{storeys}, single occupancy; the "
            "self-certified permit route is open"
        )

    statuses = [c.status for c in checks]
    missing = list(dict.fromkeys(f for c in checks for f in c.missing_facts))
    if "fail" in statuses:
        status = "fail"
    elif "needs_input" in statuses:
        status = "incomplete"
    else:
        status = "pass"
    assessed = [c for c in checks if c.status != "not_applicable"]
    if status == "pass":
        verdict = f"No issues found in the {len(assessed)} checks run ({rb.version})"
    else:
        waiting = sum(1 for c in checks if c.status == "needs_input")
        pending = (
            f"{waiting} check{'s' if waiting != 1 else ''} "
            f"need{'s' if waiting == 1 else ''} more information "
            f"({', '.join(FACT_LABELS.get(m, m) for m in missing)})"
        )
        if status == "fail":
            verdict = (
                f"{len(violations)} issue{'s' if len(violations) != 1 else ''} found"
            )
            verdict += f"; {pending}" if waiting else ""
            verdict += f" ({rb.version})"
        else:
            verdict = f"Incomplete: {pending}; no issues found in the others"

    tfa = facts.total_floor_area_sqm
    fsi_area = tfa if tfa is not None else facts.built_up_area_sqm
    cov = merged_by_id["coverage"]
    park = merged_by_id["parking"]
    park_required = _consistent([o.required for _, o in parking.outcomes])
    not_checked = list(NOT_CHECKED)
    for item in rb.not_applied:
        not_checked.append(
            f"{item['title']} ({item['notification']}): {item['reason']}"
        )

    return ComplianceEvaluation(
        status=status,  # type: ignore[arg-type]
        is_compliant=status == "pass",
        summary_verdict=verdict,
        violations=violations,
        checks=checks,
        missing_facts=missing,
        not_checked=not_checked,
        rules_version=rb.version,
        coverage_percent=round(
            facts.ground_coverage_sqm / facts.plot_area_sqm * 100, 2
        ),
        # Summary limits only when every case has the same one (the checks
        # carry the per-case detail).
        max_coverage_percent=(
            _consistent([o.required for _, o in coverage.outcomes])
            if cov.status in ("pass", "fail")
            else None
        ),
        fsi_actual=round(fsi_area / facts.plot_area_sqm, 2),
        fsi_basis="total_floor_area" if tfa is not None else "built_up_area",
        base_fsi=_consistent([b for b, _ in fsi_limits]),
        max_fsi_permitted=_consistent([m for _, m in fsi_limits]),
        parking_required=(
            int(park_required)
            if park.status in ("pass", "fail") and park_required is not None
            else None
        ),
        parking_slots_provided=facts.parking_slots_provided,
        concessions_eligible=eligible,
        applied_concessions=list(dict.fromkeys(applied)),
        rule_citations=list(dict.fromkeys(c.rule_reference for c in checks)),
    )
