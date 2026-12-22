"""Stage rules and query generation for an application (no I/O).

Stages, in order: start, documents, facts_review, scrutiny, queries,
fee_estimate, inspection_readiness, ready_to_submit. Moving forward goes through
:func:`check_advance`; moving back is always allowed (:func:`can_go_back`).
Nothing here approves a plan: ``ready_to_submit`` only means the self-assessment
has no unresolved queries or unconfirmed documents (or the user acknowledged
them).

Python 3.9 compatible.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

STAGES: Tuple[str, ...] = (
    "start",
    "documents",
    "facts_review",
    "scrutiny",
    "queries",
    "fee_estimate",
    "inspection_readiness",
    "ready_to_submit",
)

# Facts the engine cannot run without (app/pdf_intel/normalizer.py REQUIRED_FACTS).
REQUIRED_FACTS: Tuple[str, ...] = (
    "jurisdiction",
    "occupancy",
    "plot_area_sqm",
    "built_up_area_sqm",
)
START_FACTS: Tuple[str, ...] = ("jurisdiction", "occupancy")

OPEN_QUERY_STATUSES = ("open", "answered")  # not yet resolved by a re-scrutiny


class WorkflowError(Exception):
    """A stage move or action the current state does not allow (HTTP 409)."""

    def __init__(self, message: str, code: str = "not_allowed") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def next_stage(stage: str) -> Optional[str]:
    i = STAGES.index(stage)
    return STAGES[i + 1] if i + 1 < len(STAGES) else None


def stage_index(stage: str) -> int:
    return STAGES.index(stage)


def missing(facts: Dict[str, Any], keys: Iterable[str]) -> List[str]:
    return [k for k in keys if facts.get(k) is None]


def check_advance(
    *,
    stage: str,
    facts: Dict[str, Any],
    has_plan_drawing: bool,
    manual_entry: bool,
    scrutinised_version: Optional[int],
    facts_version: int,
    open_queries: int,
    acknowledge_open_queries: bool,
    unconfirmed_items: int = 0,
    acknowledge_unconfirmed_items: bool = False,
) -> str:
    """The stage after ``stage``, or raise WorkflowError naming what is missing."""
    target = next_stage(stage)
    if target is None:
        raise WorkflowError("The application is already at its last stage.", "last")

    if stage == "start":
        absent = missing(facts, START_FACTS)
        if absent:
            raise WorkflowError(
                "Enter " + ", ".join(absent) + " before moving on.", "missing_facts"
            )
    elif stage == "documents":
        if not (has_plan_drawing or manual_entry):
            raise WorkflowError(
                "Upload the plan drawing, or choose to enter the facts by hand.",
                "no_drawing",
            )
    elif stage == "facts_review":
        absent = missing(facts, REQUIRED_FACTS)
        if absent:
            raise WorkflowError(
                "Facts still not stated: " + ", ".join(absent) + ".", "missing_facts"
            )
    elif stage == "scrutiny":
        if scrutinised_version is None:
            raise WorkflowError("Run scrutiny first.", "no_scrutiny")
    elif scrutinised_version != facts_version:  # every stage after scrutiny
        raise WorkflowError(
            "The facts changed since the last scrutiny; run it again.",
            "stale_scrutiny",
        )
    elif stage == "queries":
        if open_queries and not acknowledge_open_queries:
            raise WorkflowError(
                f"{open_queries} quer{'y is' if open_queries == 1 else 'ies are'} "
                "still open. Resolve them, or acknowledge them to continue.",
                "open_queries",
            )
    elif stage == "inspection_readiness":
        if unconfirmed_items and not acknowledge_unconfirmed_items:
            raise WorkflowError(
                f"{unconfirmed_items} document{'' if unconfirmed_items == 1 else 's'} "
                "not confirmed yet. Confirm, or acknowledge to continue.",
                "unconfirmed_items",
            )
    return target


def can_go_back(stage: str, target: str) -> bool:
    return target in STAGES and stage_index(target) < stage_index(stage)


def queries_from_checks(checks: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One query per failed check or check that needs a fact (deterministic)."""
    out: List[Dict[str, Any]] = []
    for c in checks:
        status = c.get("status")
        if status not in ("fail", "needs_input"):
            continue
        missing_facts = list(c.get("missing_facts") or [])
        detail = (c.get("detail") or "").strip()
        parameter = c.get("parameter") or c.get("id") or ""
        if status == "needs_input":
            names = ", ".join(m.replace("_", " ") for m in missing_facts) or "a fact"
            # The engine's own note already says what is missing and why.
            message = detail or f"The plan does not state {names}."
        else:
            message = detail or f"{parameter} does not meet the limit."
        out.append(
            {
                "check_id": c.get("id") or parameter,
                "kind": status,
                "parameter": parameter,
                "rule_reference": c.get("rule_reference") or "",
                "message": message,
                "missing_facts": missing_facts,
            }
        )
    return out


def reconcile(
    existing: Dict[str, Dict[str, Any]], current: List[Dict[str, Any]], run: int
) -> Tuple[List[Dict[str, Any]], List[str], List[str], List[str]]:
    """Compare stored queries with the latest scrutiny.

    ``existing`` maps check_id -> {"status": ...}. Returns ``(upserts,
    opened, resolved, reopened)``: ``upserts`` are the current queries to
    store (status chosen here), the rest are lists of check ids for the
    timeline. A query whose check no longer fails is resolved; one still
    failing after an answer goes back to open; one that failed again after
    being resolved reopens.
    """
    upserts: List[Dict[str, Any]] = []
    opened: List[str] = []
    reopened: List[str] = []
    seen = set()
    for q in current:
        seen.add(q["check_id"])
        prior = existing.get(q["check_id"])
        row = dict(q)
        if prior is None:
            row["status"] = "open"
            row["opened_in_run"] = run
            row["resolved_in_run"] = None
            opened.append(q["check_id"])
        elif prior["status"] == "resolved":
            row["status"] = "open"
            row["opened_in_run"] = run
            row["resolved_in_run"] = None
            reopened.append(q["check_id"])
        else:
            if prior["status"] == "answered":
                reopened.append(q["check_id"])
            row["status"] = "open"
        upserts.append(row)
    resolved = [
        cid
        for cid, prior in existing.items()
        if cid not in seen and prior["status"] != "resolved"
    ]
    return upserts, opened, resolved, reopened


def run_diff(
    current: List[Dict[str, Any]], opened: List[str], reopened: List[str]
) -> List[str]:
    """Check ids still outstanding from the previous run (neither new nor reopened)."""
    moved = set(opened) | set(reopened)
    return [q["check_id"] for q in current if q["check_id"] not in moved]


def changed_facts(
    before: Optional[Dict[str, Any]], after: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Facts that differ between two runs (``None`` = not stated)."""
    if before is None:
        return []
    return [
        {"fact": k, "from": before.get(k), "to": after.get(k)}
        for k in sorted(set(before) | set(after))
        if before.get(k) != after.get(k)
    ]
