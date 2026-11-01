"""Parsing Claude's allocation replies."""
from __future__ import annotations

import json
import math
from typing import Sequence


def parse_allocations(
    text: str, names: Sequence[str], *, key: str,
) -> tuple[dict[str, float] | None, str, list[str]]:
    """Parse a {"rationale", "allocations": [{key: name, "weight": w}, ...]} reply into weights per name.

    Returns (weights or None if unusable, rationale, issues). Missing names get weight 0,
    out-of-range weights are clipped to [0, 1], and a total above 1 is scaled down to 1.
    """
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None, "", [f"reply was not valid JSON: {str(text)[:200]!r}"]
    if not isinstance(data, dict) or not isinstance(data.get("allocations"), list):
        return None, "", ["reply had no allocations list"]

    issues = []
    weights = {n: 0.0 for n in names}
    seen = set()
    for item in data["allocations"]:
        if not isinstance(item, dict):
            issues.append(f"ignored allocation {item!r}")
            continue
        name, weight = item.get(key), item.get("weight")
        if name not in weights:
            issues.append(f"ignored unknown {key} {name!r}")
            continue
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            issues.append(f"ignored non-numeric weight for {name}: {weight!r}")
            continue
        try:
            value = float(weight)
        except OverflowError:  # an integer too large for a float
            value = math.inf
        if math.isnan(value):
            issues.append(f"ignored non-numeric weight for {name}: {weight!r}")
            continue
        if name in seen:
            issues.append(f"{name} listed twice; using the last weight")
        seen.add(name)
        clipped = min(1.0, max(0.0, value))
        if clipped != value:
            issues.append(f"{name} weight {weight} clipped to {clipped}")
        weights[name] = clipped
    missing = [n for n in names if n not in seen]
    if missing:
        issues.append(f"no weight for {', '.join(missing)}; treated as 0")
    total = sum(weights.values())
    if total > 1 + 1e-9:
        issues.append(f"weights summed to {total:.4f}; scaled down to 1")
        weights = {n: w / total for n, w in weights.items()}
    rationale = str(data.get("rationale", "")).strip()[:1000]
    return weights, rationale, issues
