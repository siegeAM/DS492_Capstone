"""Parse the planner output from the decoupled style-transfer paper."""

from __future__ import annotations

import re
from dataclasses import dataclass

_STEP = re.compile(r"^\s*\d+\.\s*([^:]{2,80}):\s*(.+)$")
_INTERACTION = re.compile(r"interaction\s+plan\s*:", re.IGNORECASE)


@dataclass
class Step:
    name: str
    description: str


@dataclass
class Interaction:
    left: str
    right: str


@dataclass
class Plan:
    steps: list[Step]
    interactions: list[Interaction]
    raw: str
    used_fallback: bool


FALLBACK_RAW = """Plan:
1. Core Message: Restate every fact in the original sentence, including names, numbers, times, and negations.
2. Style Render: Recast that message in the target style.
3. Polish: Smooth the wording without dropping a fact.

Interaction plan: Core Message & Polish
"""


def normalize_name(name: str) -> str:
    cleaned = re.sub(r"\s+agent$", "", name.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).lower()


def parse_plan(raw: str) -> Plan | None:
    marker = _INTERACTION.search(raw)
    if marker is None:
        return None
    steps: list[Step] = []
    for line in raw[: marker.start()].splitlines():
        match = _STEP.match(line.strip())
        if match:
            steps.append(Step(match.group(1).strip(), match.group(2).strip()))
    if not 3 <= len(steps) <= 5:
        return None
    interactions: list[Interaction] = []
    for chunk in re.split(r"[;\n]", raw[marker.end() :]):
        if "&" not in chunk:
            continue
        left, right = chunk.split("&", 1)
        left = left.strip(" .:-")
        right = right.strip(" .:-")
        if left and right:
            interactions.append(Interaction(left, right))
    if not interactions:
        return None
    return Plan(steps=steps, interactions=interactions, raw=raw.strip(), used_fallback=False)


def fallback_plan() -> Plan:
    parsed = parse_plan(FALLBACK_RAW)
    if parsed is None:
        raise RuntimeError("built-in fallback plan does not parse")
    parsed.used_fallback = True
    return parsed


def partners(plan: Plan, step_name: str) -> list[Interaction]:
    key = normalize_name(step_name)
    return [
        item
        for item in plan.interactions
        if key in {normalize_name(item.left), normalize_name(item.right)}
    ]
