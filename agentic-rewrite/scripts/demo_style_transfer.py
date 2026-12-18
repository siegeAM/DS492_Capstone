#!/usr/bin/env python3
"""Run the paper pipeline and the checker-backed pipeline on the same sentences.

--llm stub uses no credits and shows the control flow.
--llm openrouter calls the hosted model. Spend is capped at $1 and 40 calls.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.style_transfer.llm import DEFAULT_MODEL, OpenRouterLLM, StubLLM, load_project_env
from src.style_transfer.pipeline import StyleTransfer

TASKS = [
    {
        "name": "poetry-flight",
        "style": "poetry",
        "text": "The flight to Boston does not leave until 6:15.",
    },
    {
        "name": "negative-apples",
        "style": "negative",
        "text": "The apples on it are so great.",
    },
]


def main() -> None:
    load_project_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llm", choices=("stub", "openrouter"), default="openrouter")
    parser.add_argument("--model", default=None)
    parser.add_argument("--max-usd", type=float, default=1.0)
    parser.add_argument(
        "--embed",
        action="store_true",
        help="Also score embedding cosine with the local DistilBERT encoder.",
    )
    args = parser.parse_args()
    if args.llm == "stub":
        llm = StubLLM()
        model_name = None
    else:
        llm = OpenRouterLLM(
            model=args.model or DEFAULT_MODEL,
            max_usd=args.max_usd,
        )
        model_name = llm.model
        print(f"OpenRouter model: {model_name}  cap: ${args.max_usd:.2f}")

    embed = None
    if args.embed:
        from src.style_transfer.metrics import DistilBertSimilarity

        embed = DistilBertSimilarity()

    system = StyleTransfer(llm)
    results = []
    for task in TASKS:
        print(f"\n=== {task['name']}  style={task['style']}")
        print(f"source: {task['text']}")
        for mode in ("paper", "checker"):
            result = system.run(task["text"], task["style"], mode=mode, embed=embed)
            results.append({"task": task["name"], **result.as_dict()})
            metrics = result.metrics
            print(
                f"[{mode}] retention={metrics['retention']:.2f} "
                f"missing={metrics['missing'] or '-'} "
                f"calls={result.llm_calls} "
                f"usd=${result.usd:.4f} "
                f"fallback={result.plan_fallback}"
            )
            print(f"  {result.output}")

    if model_name is not None:
        print(
            f"\nCalls: {llm.calls}  "
            f"tokens: {llm.prompt_tokens} in / {llm.completion_tokens} out  "
            f"spent: ${llm.usd:.4f}"
        )

    out = ROOT / "outputs"
    out.mkdir(exist_ok=True)
    path = out / f"style_transfer_{args.llm}.json"
    path.write_text(json.dumps(results, indent=2))
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
