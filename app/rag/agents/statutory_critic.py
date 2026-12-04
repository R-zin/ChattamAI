"""Statutory critic: hands the symbolic engine's findings to the rest of the graph.

The engine (app/rules/evaluator.py) already applies every relaxation it models
from the gazette (small plots under Rule 50, the Rule 26(4) yard reductions),
so nothing is exonerated here. Earlier versions dropped findings using
"concessions" that do not exist in KPBR / KMBR.
"""

from __future__ import annotations

from typing import Any, Dict, List

from app.rules.models import RuleViolation


def critique_violations(
    violations: List[RuleViolation],
    evaluation: Dict[str, Any],
) -> Dict[str, Any]:
    """Pass the engine's verdict through in the shape the graph expects."""
    return {
        "active_violations": list(violations),
        "exonerated_violations": [],
        "is_compliant": bool(evaluation.get("is_compliant")),
        "status": evaluation.get("status"),
        "eligible_concessions": list(evaluation.get("concessions_eligible", [])),
        "applied_concessions": list(evaluation.get("applied_concessions", [])),
    }
