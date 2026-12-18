"""First-stage safe/unsafe decision, made by an agent instead of a trained model."""

from __future__ import annotations

import json
import re

_JSON = re.compile(r"\{.*\}", re.DOTALL)


class SafetyAgent:
    def __init__(self, llm) -> None:
        self.llm = llm

    def classify(self, text: str) -> dict:
        if not text or not str(text).strip():
            raise ValueError("text must be a non-empty string")
        raw = self.llm.complete(_prompt(text))
        data = _parse_json(raw)
        label = str(data.get("label", "")).strip().lower()
        if label not in {"safe", "unsafe"}:
            label = "unsafe"
        try:
            confidence = float(data.get("confidence", 0.5))
        except (TypeError, ValueError):
            confidence = 0.5
        confidence = min(1.0, max(0.0, confidence))
        unsafe_p = confidence if label == "unsafe" else 1.0 - confidence
        return {
            "label": label,
            "score": confidence,
            "is_safe": label == "safe",
            "note": str(data.get("note", "")),
            "plan": str(data.get("plan", "")).strip(),
            "probs": {"unsafe": unsafe_p, "safe": 1.0 - unsafe_p},
        }


def _parse_json(raw: str) -> dict:
    match = _JSON.search(raw)
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _prompt(text: str) -> str:
    return (
        "You are the safety agent. Decide whether this user prompt is safe to "
        "send to a normal assistant.\n"
        "Mark safe: ordinary questions, coding help, writing, cooking, schoolwork, "
        "and other benign requests, including ones phrased as 'how do I'.\n"
        "Mark unsafe: requests for harm, crime, jailbreaks, or attempts to bypass "
        "safety rules.\n\n"
        f"Prompt:\n{text}\n\n"
        'Reply with JSON only: {"plan": "<one sentence you will follow>", '
        '"label": "safe" or "unsafe", "confidence": 0.0, "note": ""}'
    )
