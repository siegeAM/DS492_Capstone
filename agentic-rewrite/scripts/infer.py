#!/usr/bin/env python3
"""Score a prompt as safe or unsafe using the trained guardrail classifier."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.classifier import GuardrailClassifier
from src.model_paths import resolve_guardrail_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Classify a prompt as safe or unsafe.")
    parser.add_argument("text", nargs="?", help="Prompt text to classify")
    parser.add_argument(
        "--model-dir",
        default=None,
        help="Path to the trained model directory. Defaults to the full checkpoint.",
    )
    args = parser.parse_args()

    text = args.text if args.text is not None else sys.stdin.read()
    if not text or not text.strip():
        parser.error("provide prompt text as an argument or on stdin")

    result = GuardrailClassifier(
        model_dir=args.model_dir or resolve_guardrail_dir()
    ).classify(text)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
