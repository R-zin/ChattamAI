"""Fee estimate and submission readiness from the sourced rulebooks (no I/O).

Everything here is worked out from ``fees``, ``submission`` and ``inspection``
in ``app/rules/data/kbr_rules.json`` (each entry cites its gazette page). It is
an estimate and a checklist for the applicant: the local body sets the fee it
charges and decides what it needs. A fact the plan does not state is never
assumed; every case it leaves open is worked out and returned.

Python 3.9 compatible.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.rules.models import PanchayatCategory, PlanFacts
from app.rules.rulebook import Rulebook, rulebook_for

NOT_IN_ESTIMATE = (
    "Additional fee for a floor space index above the base limit (see the FSI check)",
    "Layout approval, plot subdivision, wells, compound walls and other separate items",
    "Regularisation, renewal and any tax, cess or charge under another law",
)


def _num(value: float) -> str:
    return f"{value:g}"


def _slab(value: float, limits: Sequence[float]) -> int:
    """Index of the slab ``value`` falls in; each limit belongs to its lower slab."""
    for i, limit in enumerate(limits):
        if value <= limit:
            return i
    return len(limits)


def _slab_label(index: int, limits: Sequence[float]) -> str:
    if index == 0:
        return f"up to {_num(limits[0])} m²"
    if index == len(limits):
        return f"above {_num(limits[-1])} m²"
    return f"above {_num(limits[index - 1])} up to {_num(limits[index])} m²"


def low_risk_match(
    rb: Rulebook, facts: PlanFacts
) -> Optional[Tuple[Dict[str, Any], List[str]]]:
    """The low-risk row (Rule 2(1)(bna)) the plan can fall under, with what is still to confirm."""
    for row in rb.low_risk["rows"]:
        if row["occupancy"] != facts.occupancy.value:
            continue
        if facts.built_up_area_sqm >= row["built_up_lt"]:
            continue
        floors = facts.number_of_floors
        if "max_storeys" in row and floors is not None and floors > row["max_storeys"]:
            continue
        subtype = facts.occupancy_subtype
        if (
            "subtypes" in row
            and subtype is not None
            and subtype.value not in row["subtypes"]
        ):
            continue
        conditions = [f"it is {row['condition']}"] if "condition" in row else []
        if "max_storeys" in row and floors is None:
            conditions.append(f"it has at most {row['max_storeys']} storeys")
        return row, conditions
    return None


def _exemption(
    rb: Rulebook, facts: PlanFacts
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """``(exemption, facts still needed)``; None when it cannot apply."""
    ex = rb.fees.get("exemption")
    if (
        ex is None
        or facts.occupancy.value != ex["occupancy"]
        or facts.built_up_area_sqm > ex["built_up_le"]
    ):
        return None, []
    category = facts.panchayat_category
    if category is not None and category != PanchayatCategory(ex["panchayat_category"]):
        return None, []
    units, floors = facts.dwelling_units, facts.number_of_floors
    if units is not None and units > ex["max_dwelling_units"]:
        return None, []
    if floors is not None and floors > ex["max_storeys"]:
        return None, []
    needed = [
        name
        for name, value in (
            ("panchayat_category", category),
            ("dwelling_units", units),
            ("number_of_floors", floors),
        )
        if value is None
    ]
    return ex, needed


def estimate_fees(facts: PlanFacts) -> Dict[str, Any]:
    """Application and permit fee for one new building of one occupancy.

    ``scenarios`` holds one entry per case the facts leave open: Municipal
    Corporation or Council (the plan does not say which), and exempt or not when
    a fact the exemption depends on is not stated.
    """
    rb = rulebook_for(facts.jurisdiction)
    fees = rb.fees
    area = facts.built_up_area_sqm
    app_fee, permit = fees["application"], fees["permit"]
    app_i = _slab(area, app_fee["slabs_le"])
    permit_i = _slab(area, permit["slabs_le"])
    rates = next(
        r["rates"] for r in permit["rows"] if facts.occupancy.value in r["occupancies"]
    )
    exemption, needed = _exemption(rb, facts)
    exempt_for_sure = exemption is not None and not needed

    scenarios: List[Dict[str, Any]] = []
    if not exempt_for_sure:
        for row in app_fee["rows"]:
            rate = rates[row["body"]][permit_i]
            permit_fee = round(rate * area, 2)
            application_fee = row["amounts"][app_i]
            scenarios.append(
                {
                    "id": row["body"],
                    "label": row["label"]
                    if exemption is None
                    else f"{row['label']}, exemption does not apply",
                    "exempt": False,
                    "application_fee": application_fee,
                    "application_slab": _slab_label(app_i, app_fee["slabs_le"]),
                    "permit_rate_per_sqm": rate,
                    "permit_slab": _slab_label(permit_i, permit["slabs_le"]),
                    "permit_fee": permit_fee,
                    "total": round(application_fee + permit_fee, 2),
                }
            )
    sources = [app_fee["source"], permit["source"]]
    if exemption is not None:
        sources.append(exemption["source"])
        scenarios.append(
            {
                "id": "exempt",
                "label": (
                    f"Category {exemption['panchayat_category']} panchayat, single or "
                    f"dual family house up to {_num(exemption['built_up_le'])} m² and "
                    f"{exemption['max_storeys']} storeys"
                ),
                "exempt": True,
                "application_fee": 0,
                "application_slab": None,
                "permit_rate_per_sqm": 0,
                "permit_slab": None,
                "permit_fee": 0,
                "total": 0,
            }
        )
    totals = [s["total"] for s in scenarios]
    return {
        "currency": "INR",
        "built_up_area_sqm": area,
        "scenarios": scenarios,
        "total_min": min(totals),
        "total_max": max(totals),
        "missing_facts": needed,
        "assumptions": [
            {"text": n["text"], "citation": rb.cite(n["source"])} for n in fees["notes"]
        ],
        "not_included": list(NOT_IN_ESTIMATE),
        "sources": [_source(rb, s) for s in sources],
        "rules_version": rb.version,
        "not_applied": _not_applied(rb),
    }


def _source(rb: Rulebook, src: Dict[str, Any]) -> Dict[str, str]:
    return {"citation": rb.cite(src), "url": rb.documents[src["doc"]]["url"]}


def _not_applied(rb: Rulebook) -> List[str]:
    return [
        f"{i['title']} ({i['notification']}): {i['reason']}" for i in rb.not_applied
    ]


def _fire_item(rb: Rulebook, facts: PlanFacts) -> Optional[Dict[str, Any]]:
    """Fire clearance item of Table A, or None when the table does not list the plan.

    Each case has its own id, so confirming one never carries over to another
    after the facts change.
    """
    fire = rb.submission["fire"]
    occupancy, area, height = (
        facts.occupancy.value,
        facts.built_up_area_sqm,
        facts.building_height_m,
    )
    noc = "No-objection certificate from the Department of Fire and Rescue Services"
    if occupancy in fire["always_occupancies"]:
        return _item("fire_noc", noc, [_source(rb, fire["always_source"])])
    if occupancy not in fire["listed_occupancies"]:
        return None
    top = _num(fire["noc_height_gt"])
    if area > fire["noc_area_gt"] or (
        height is not None and height > fire["noc_height_gt"]
    ):
        return _item("fire_noc", noc, [_source(rb, fire["noc_source"])])
    declared = fire["declaration_area_gt"] < area < fire["declaration_area_lt"]
    declaration = (
        "Fire safety self-declaration (Appendix L) with the architect's or "
        "engineer's certificate; a copy goes to the nearest fire station"
    )
    if height is not None:
        if not declared:
            return None
        return _item(
            "fire_declaration", declaration, [_source(rb, fire["declaration_source"])]
        )
    # Height not stated: which one applies depends on it.
    if declared:
        return _item(
            "fire_declaration_or_noc",
            f"{declaration}. If the building is higher than {top} m: {noc.lower()}",
            [
                _source(rb, fire["declaration_source"]),
                _source(rb, fire["noc_source"]),
            ],
            missing_facts=["building_height_m"],
        )
    return _item(
        "fire_noc_if_high",
        noc,
        [_source(rb, fire["noc_source"])],
        only_if=f"the building is higher than {top} m",
        missing_facts=["building_height_m"],
    )


def _item(
    id_: str,
    label: str,
    sources: List[Dict[str, str]],
    only_if: Optional[str] = None,
    missing_facts: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "id": id_,
        "label": label,
        "only_if": only_if,
        "missing_facts": missing_facts or [],
        "sources": sources,
    }


def _route(rb: Rulebook, facts: PlanFacts) -> Dict[str, Any]:
    """Which permit route the plan can use: self-certified, or the ordinary permit."""
    insp = rb.inspection
    conditions: List[str] = []
    sources: List[Dict[str, Any]] = []
    basis = None
    low = low_risk_match(rb, facts)
    medium = insp["medium_risk"]
    subtype = facts.occupancy_subtype
    is_medium = (
        facts.occupancy.value == medium["occupancy"]
        and facts.built_up_area_sqm <= medium["built_up_le"]
        and (subtype is None or subtype.value != "pcb_white_category")
    )
    if low is not None:
        basis = "low_risk"
        conditions += low[1]
        sources.append(rb.low_risk["source"])
    if is_medium:
        green = f"it is {medium['condition']}"
        if low is None:
            basis = "medium_risk_industrial"
            conditions.append(green)
        else:  # G1 with no category stated: either class opens the route
            conditions = [" or ".join([*conditions, green])]
        sources.append(medium["source"])
    if basis is None:
        return {
            "id": "permit",
            "label": "Building permit",
            "basis": None,
            "conditions": [],
            "sources": [],
        }
    if low is not None and rb.low_risk["single_occupancy_only"]:
        conditions.append("the building has a single occupancy")
    if "excavation" in insp:
        conditions.append(
            f"no excavation is deeper than {_num(insp['max_excavation_m'])} m"
        )
        sources.append(insp["excavation"]["source"])
    sources.append(insp["self_certified_scope"]["source"])
    return {
        "id": "self_certified",
        "label": "Self-certified permit",
        "basis": basis,
        "conditions": conditions,
        "sources": [_source(rb, s) for s in sources],
    }


def submission_readiness(facts: PlanFacts) -> Dict[str, Any]:
    """Permit route, documents to have ready, site clearances and the plinth steps.

    ``documents`` are the items the applicant confirms. ``clearances`` depend on
    the site, which the plan facts do not describe, so they are listed to look
    through, never marked as needed or not.
    """
    rb = rulebook_for(facts.jurisdiction)
    sub, insp = rb.submission, rb.inspection
    route = _route(rb, facts)
    documents = [
        _item(
            d["id"],
            d["label"],
            [_source(rb, s) for s in d["sources"]],
            only_if=d.get("only_if"),
        )
        for d in sub["documents"]
    ]
    fire = _fire_item(rb, facts)
    if fire is not None:
        documents.append(fire)
    # The self-certified route has conditions, so its fallback is shown with it.
    routes = (
        ("self_certified", "permit", "any")
        if route["id"] == "self_certified"
        else ("permit", "any")
    )
    return {
        "route": route,
        "documents": documents,
        "clearances": [
            {
                "id": c["id"],
                "when": c["when"],
                "authority": c["authority"],
                "sources": [_source(rb, c["source"])],
            }
            for c in sub["clearances"]
        ],
        "site_verification": {
            "text": (
                "If the ownership papers, site plan and drawings are verified "
                "electronically and accepted, a site visit is not mandatory before the "
                "permit; the site is then verified at the plinth level inspection."
            ),
            "sources": [_source(rb, insp["site_verification"]["source"])],
        },
        "steps": [
            {
                "route": s["route"],
                "text": s["text"],
                "sources": [_source(rb, s["source"])],
            }
            for s in insp["steps"]
            if s["route"] in routes
        ],
        "gap": insp.get("gap"),
        "rules_version": rb.version,
        "not_applied": _not_applied(rb),
    }
