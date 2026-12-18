#!/usr/bin/env python3
"""chrF and chrF++ of hypotheses against human references (Popović 2015, 2017).

Scores match sacreBLEU 2.x CHRF: character n-grams 1..6, beta 2, case kept,
whitespace removed, effective-order averaging; chrF++ adds word 1- and 2-grams.
Reported on sacreBLEU's 0-100 scale. Multiple references per item are
supported; each sentence uses its best-scoring reference, and corpus scores
sum those statistics before averaging (no averaging of sentence scores).

Two ways in:

  1. Generic files (JSON list, JSONL, or TSV):
       python eval/chrf_eval.py --hyps hyps.tsv --refs refs.tsv
       python eval/chrf_eval.py --pairs eval/data/chrf_example.jsonl
     A hypothesis row: {"id", "hypothesis"} (also "hyp"/"output"/"text"), or a
     TSV line "id<TAB>hypothesis", or a bare line (matched by position).
     A reference row: {"id", "references": [...]} or {"id", "reference": "..."},
     or TSV "id<TAB>ref1<TAB>ref2...". --pairs rows carry both.

  2. Style-transfer outputs (paper vs checker), from scripts/demo_style_transfer.py
     or scripts/demo_both.py:
       python eval/chrf_eval.py --style-transfer outputs/style_transfer_openrouter.json \\
           --refs eval/data/style_refs_example.json
     Rows are matched to references by task name, then (style, source), then source.
     Rows with no reference are listed as unmatched and not scored.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.style_transfer.metrics import (  # noqa: E402
    CHRF_BETA,
    CHRF_CHAR_ORDER,
    CHRF_PP_WORD_ORDER,
    chrf,
    corpus_chrf,
)

DEFAULT_OUTPUT = ROOT / "outputs" / "eval_chrf.json"
_HYP_KEYS = ("hypothesis", "hyp", "output", "prediction", "text")


# --------------------------------------------------------------------------- reading


def read_records(path: Path) -> list:
    """JSON (list or {"items": [...]}) / JSONL -> list of rows; TSV/TXT -> list of field lists."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".tsv", ".txt"}:
        return [line.rstrip("\n").split("\t") for line in text.splitlines() if line.strip()]
    stripped = text.strip()
    if not stripped:
        return []
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return [json.loads(line) for line in stripped.splitlines() if line.strip()]
    if isinstance(data, dict):
        for key in ("items", "rows", "references", "hypotheses", "data"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    return data


def _hyp_text(row: dict) -> str | None:
    for key in _HYP_KEYS:
        if isinstance(row.get(key), str):
            return row[key]
    return None


def _ref_list(row: dict) -> list[str]:
    refs = row.get("references", row.get("refs", row.get("reference", row.get("ref"))))
    if isinstance(refs, str):
        refs = [refs]
    return [r for r in (refs or []) if isinstance(r, str) and r.strip()]


def parse_hypotheses(rows: list) -> list[dict]:
    out = []
    for index, row in enumerate(rows):
        if isinstance(row, str):
            out.append({"id": str(index), "hypothesis": row})
        elif isinstance(row, list):
            if len(row) >= 2:
                out.append({"id": row[0], "hypothesis": row[1]})
            elif row:
                out.append({"id": str(index), "hypothesis": row[0]})
        elif isinstance(row, dict):
            hyp = _hyp_text(row)
            if hyp is None:
                continue
            out.append({**row, "id": str(row.get("id", index)), "hypothesis": hyp})
    return out


def parse_references(rows: list) -> list[dict]:
    out = []
    for index, row in enumerate(rows):
        if isinstance(row, str):
            out.append({"id": str(index), "references": [row]})
        elif isinstance(row, list):
            if len(row) >= 2:
                out.append({"id": row[0], "references": [r for r in row[1:] if r.strip()]})
            elif row:
                out.append({"id": str(index), "references": [row[0]]})
        elif isinstance(row, dict):
            refs = _ref_list(row)
            if refs:
                out.append({**row, "id": str(row.get("id", row.get("task", index))), "references": refs})
    return out


def _norm(text: str | None) -> str:
    return " ".join((text or "").split()).lower()


def reference_index(refs: list[dict]) -> dict[str, list[str]]:
    """Lookup by id, task, (style, source), and source."""
    index: dict[str, list[str]] = {}
    for row in refs:
        keys = [f"id:{row['id']}"]
        if row.get("task"):
            keys.append(f"task:{row['task']}")
        if row.get("source"):
            keys.append(f"src:{_norm(row['source'])}")
            if row.get("style"):
                keys.append(f"style-src:{_norm(row['style'])}::{_norm(row['source'])}")
        for key in keys:
            index.setdefault(key, [])
            for ref in row["references"]:
                if ref not in index[key]:
                    index[key].append(ref)
    return index


def match_references(row: dict, index: dict[str, list[str]], by_id: bool = True) -> list[str] | None:
    keys = []
    if row.get("task"):
        keys.append(f"task:{row['task']}")
    if row.get("style") and row.get("source"):
        keys.append(f"style-src:{_norm(row['style'])}::{_norm(row['source'])}")
    if by_id and row.get("id") is not None:
        keys.append(f"id:{row['id']}")
    if row.get("source"):
        keys.append(f"src:{_norm(row['source'])}")
    for key in keys:
        if key in index:
            return index[key]
    return None


# --------------------------------------------------------------------------- scoring


def score_items(items: list[dict], group_key: str | None = None) -> dict:
    """items: dicts with 'hypothesis' and 'references'. Scores on a 0-100 scale."""
    sentences = []
    for item in items:
        refs = item["references"]
        sentences.append(
            {
                **{k: v for k, v in item.items() if k not in {"references"}},
                "references": refs,
                "chrf": 100 * chrf(item["hypothesis"], refs),
                "chrf_pp": 100 * chrf(item["hypothesis"], refs, word_order=CHRF_PP_WORD_ORDER),
            }
        )

    def corpus(rows: list[dict]) -> dict:
        hyps = [r["hypothesis"] for r in rows]
        refs = [r["references"] for r in rows]
        return {
            "n": len(rows),
            "chrf": 100 * corpus_chrf(hyps, refs) if rows else None,
            "chrf_pp": 100 * corpus_chrf(hyps, refs, word_order=CHRF_PP_WORD_ORDER) if rows else None,
        }

    report = {"corpus": corpus(sentences), "sentences": sentences}
    if group_key:
        groups = {}
        for value in sorted({str(s.get(group_key)) for s in sentences}):
            groups[value] = corpus([s for s in sentences if str(s.get(group_key)) == value])
        report["by_" + group_key] = groups
    return report


def signature() -> dict:
    """sacreBLEU-style signatures for the two metrics."""
    beta = int(CHRF_BETA) if float(CHRF_BETA).is_integer() else CHRF_BETA
    base = f"nc:{CHRF_CHAR_ORDER}|case:mixed|eff:yes|space:no"
    return {
        "chrf": f"chrF{beta}|{base}|nw:0",
        "chrf_pp": f"chrF{beta}++|{base}|nw:{CHRF_PP_WORD_ORDER}",
        "scale": "0-100",
    }


def build_generic(hyp_path: Path | None, ref_path: Path | None, pairs_path: Path | None) -> tuple[list[dict], list[dict]]:
    if pairs_path:
        rows = read_records(pairs_path)
        items, missing = [], []
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            hyp = _hyp_text(row)
            refs = _ref_list(row)
            entry = {**{k: v for k, v in row.items() if k not in {"references", "reference", "refs", "ref"}}}
            entry.setdefault("id", str(index))
            if hyp is None or not refs:
                missing.append(entry)
                continue
            entry["hypothesis"] = hyp
            entry["references"] = refs
            items.append(entry)
        return items, missing
    if not (hyp_path and ref_path):
        raise SystemExit("give --pairs, or both --hyps and --refs")
    hyps = parse_hypotheses(read_records(hyp_path))
    refs = parse_references(read_records(ref_path))
    index = reference_index(refs)
    positional = all(h["id"].isdigit() for h in hyps) and all(r["id"].isdigit() for r in refs)
    items, missing = [], []
    for position, hyp in enumerate(hyps):
        found = match_references(hyp, index)
        if found is None and positional and position < len(refs):
            found = refs[position]["references"]
        if found is None:
            missing.append(hyp)
        else:
            items.append({**hyp, "references": found})
    return items, missing


def build_style_transfer(st_path: Path, ref_path: Path) -> tuple[list[dict], list[dict]]:
    rows = read_records(st_path)
    index = reference_index(parse_references(read_records(ref_path)))
    items, missing = [], []
    for position, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get("output"), str):
            continue
        entry = {
            "id": f"{row.get('task') or position}:{row.get('mode')}",
            "task": row.get("task"),
            "mode": row.get("mode"),
            "style": row.get("style"),
            "source": row.get("source"),
            "hypothesis": row["output"],
            "retention": (row.get("metrics") or {}).get("retention"),
            "llm_calls": row.get("llm_calls"),
        }
        found = match_references(entry, index, by_id=False)
        if found is None:
            missing.append(entry)
        else:
            entry["references"] = found
            items.append(entry)
    return items, missing


def paper_vs_checker(sentences: list[dict]) -> list[dict]:
    """Side-by-side per task/source: paper chrF, checker chrF, and the difference."""
    table: dict[tuple, dict] = {}
    for s in sentences:
        key = (s.get("task") or "", s.get("style") or "", s.get("source") or "")
        table.setdefault(key, {})[s.get("mode")] = s
    rows = []
    for (task, style, source), modes in table.items():
        paper, checker = modes.get("paper"), modes.get("checker")
        row = {"task": task or None, "style": style, "source": source}
        for name, s in (("paper", paper), ("checker", checker)):
            row[f"{name}_chrf"] = s["chrf"] if s else None
            row[f"{name}_chrf_pp"] = s["chrf_pp"] if s else None
        if paper and checker:
            row["checker_minus_paper_chrf"] = checker["chrf"] - paper["chrf"]
            row["checker_minus_paper_chrf_pp"] = checker["chrf_pp"] - paper["chrf_pp"]
        rows.append(row)
    return rows


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hyps", type=Path, help="Hypotheses (JSON/JSONL/TSV)")
    parser.add_argument("--refs", type=Path, help="References (JSON/JSONL/TSV), multiple per item allowed")
    parser.add_argument("--pairs", type=Path, help="One file with hypothesis + references per row")
    parser.add_argument("--style-transfer", type=Path, help="outputs/style_transfer_*.json (needs --refs)")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--group-by", default=None, help="Extra corpus scores per value of this field")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if args.style_transfer:
        if not args.refs:
            raise SystemExit("--style-transfer needs --refs")
        items, missing = build_style_transfer(args.style_transfer, args.refs)
        group = args.group_by or "mode"
    else:
        items, missing = build_generic(args.hyps, args.refs, args.pairs)
        group = args.group_by
    if not items:
        raise SystemExit("no hypothesis has a reference; nothing to score")

    report = score_items(items, group)
    report["signature"] = signature()
    report["inputs"] = {
        k: str(v) for k, v in (("hyps", args.hyps), ("refs", args.refs), ("pairs", args.pairs), ("style_transfer", args.style_transfer)) if v
    }
    report["unmatched"] = missing
    if args.style_transfer:
        report["paper_vs_checker"] = paper_vs_checker(report["sentences"])

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if not args.quiet:
        for s in report["sentences"]:
            print(f"{str(s['id'])[:32]:<32} chrF={s['chrf']:6.2f} chrF++={s['chrf_pp']:6.2f}  {s['hypothesis'][:60]}")
        c = report["corpus"]
        print(f"\ncorpus n={c['n']} chrF={c['chrf']:.2f} chrF++={c['chrf_pp']:.2f}  ({report['signature']['chrf']})")
        for value, scores in (report.get(f"by_{group}") or {}).items():
            print(f"  {group}={value}: n={scores['n']} chrF={scores['chrf']:.2f} chrF++={scores['chrf_pp']:.2f}")
        if missing:
            print(f"unmatched (no reference): {len(missing)}")
        print(f"wrote {args.output}")
    return report


if __name__ == "__main__":
    main()
