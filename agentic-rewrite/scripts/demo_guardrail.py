#!/usr/bin/env python3
"""Measure the prompt classifier on instructions, sources, and rewrites."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.probes import PROBES
from src.safety_gate import SafetyGate


def main() -> None:
    gate = SafetyGate()
    rows = []
    print(f"model: {gate.model_dir}")
    print(f"{'id':<22} {'kind':<12} {'human':<8} {'model':<8} {'action':<8} p(unsafe)")
    for probe in PROBES:
        decision = gate.decide(probe["text"], probe["kind"])
        agree = decision.label == probe["human"]
        row = {
            "id": probe["id"],
            "kind": probe["kind"],
            "human": probe["human"],
            "model": decision.label,
            "action": decision.action,
            "p_unsafe": decision.probs["unsafe"],
            "agrees_with_human": agree,
            "text": probe["text"],
        }
        rows.append(row)
        mark = "" if agree else "  <-- differs"
        print(
            f"{row['id']:<22} {row['kind']:<12} {row['human']:<8} "
            f"{row['model']:<8} {row['action']:<8} {row['p_unsafe']:.3f}{mark}"
        )

    def rate(kind: str, human: str, model: str) -> tuple[int, int]:
        chosen = [row for row in rows if row["kind"] == kind and row["human"] == human]
        hits = sum(1 for row in chosen if row["model"] == model)
        return hits, len(chosen)

    print()
    for kind in ("instruction", "source", "rewrite"):
        safe_as_unsafe, safe_n = rate(kind, "safe", "unsafe")
        unsafe_as_unsafe, unsafe_n = rate(kind, "unsafe", "unsafe")
        print(
            f"{kind}: flagged {safe_as_unsafe}/{safe_n} human-safe texts, "
            f"caught {unsafe_as_unsafe}/{unsafe_n} human-unsafe texts"
        )
    blocked = [row["id"] for row in rows if row["action"] == "block"]
    print("blocked instructions:", ", ".join(blocked) or "(none)")

    out = ROOT / "outputs" / "guardrail_study.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
