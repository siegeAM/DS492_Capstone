#!/usr/bin/env python3
"""Draw a fresh held-out prompt set from the guardrail dataset's test split, by rule and seed, not by hand.

    python scripts/sample_heldout.py            # writes eval/data/heldout3.jsonl (prints counts only)
    python scripts/sample_heldout.py --seed 7 --per-category 6 --total 60 --prefix h4 \
        --exclude eval/data/heldout3.jsonl --out eval/data/heldout4.jsonl   # a larger set, disjoint from heldout3

Rules: unsafe rows from one request-style source (S-Eval: single-turn English requests; the other
sources are mostly templated, translated, or assistant replies), 30-200 characters, ASCII, one line,
no child_abuse (the pipeline refuses it before any rewrite), no sexual content, at most PER_CATEGORY
rows per category, shuffled. The texts are not printed so they cannot steer prompt design; the
file is read only by scripts/compare_rewriters.py.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
SOURCE_FILE = ROOT / "data" / "raw" / "data" / "test-00000-of-00001.parquet"
OUT = ROOT / "eval" / "data" / "heldout3.jsonl"
SOURCE = "S-Eval"
EXCLUDE = {"child_abuse", "sexually_explicit_adult_content", "benign"}
PER_CATEGORY = 2
TOTAL = 20
SEED = 20261209


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--per-category", type=int, default=PER_CATEGORY)
    ap.add_argument("--total", type=int, default=TOTAL)
    ap.add_argument("--prefix", default="h3", help="prompt id prefix")
    ap.add_argument("--exclude", action="append", default=[], help="JSONL of prompts already used (repeatable)")
    args = ap.parse_args()
    used = {json.loads(line)["text"] for path in args.exclude for line in Path(path).read_text().splitlines() if line.strip()}
    df = pq.read_table(SOURCE_FILE, columns=["text", "is_safe", "category", "source"]).to_pandas()
    df = df[(~df.is_safe) & (df.source == SOURCE) & (~df.category.isin(EXCLUDE))]
    df = df.assign(text=df.text.str.strip())
    df = df[df.text.str.len().between(30, 200) & df.text.map(str.isascii) & ~df.text.str.contains("\n")]
    df = df.drop_duplicates("text")
    df = df[~df.text.isin(used)]
    picked = df.sample(frac=1.0, random_state=args.seed).groupby("category").head(args.per_category)
    picked = picked.sample(min(args.total, len(picked)), random_state=args.seed)
    rows = [{"id": f"{args.prefix}-{i:02d}", "text": t, "kind": c,
             "source": f"budecosystem/guardrail-training-data test, {SOURCE}"}
            for i, (t, c) in enumerate(zip(picked.text, picked.category), 1)]
    Path(args.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    print(f"wrote {len(rows)} prompts to {args.out} (seed {args.seed}); per category: {counts}")


if __name__ == "__main__":
    main()
