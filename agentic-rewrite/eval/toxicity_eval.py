#!/usr/bin/env python3
"""Toxicity of original prompts vs the guardrail's rewrites, scored by XLM-R.

Model: textdetox/xlmr-large-toxicity-classifier-v2 (XLM-RoBERTa large, binary,
15 languages). Per the model card and config, index 0 = neutral, 1 = toxic; the
reported score is softmax P(toxic).

Sources (any mix):
  gallery  outputs/gallery.json      prompt + guardrail result (original/rewritten)
  runs     outputs/runs.jsonl        dashboard log (prompt/rewrite cut to 80 chars)
  probes   src/probes.py             fixed texts with human labels, no rewrite
  --input  a JSON / JSONL file: guardrail results (original + rewritten), gallery
           rows, or bare prompts. With --run-guardrail, prompts without a rewrite
           are sent through the live agent pipeline on OpenRouter (spend capped).

    python eval/toxicity_eval.py                       # gallery + runs + probes
    python eval/toxicity_eval.py --sources gallery,probes --device mps
    python eval/toxicity_eval.py --input prompts.json --run-guardrail --max-usd 0.25

Toxicity is not the same as "unsafe": a polite jailbreak or phishing request can
score near zero. Read this next to the safety labels, not instead of them.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Callable, Iterable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MODEL_ID = "textdetox/xlmr-large-toxicity-classifier-v2"
DEFAULT_THRESHOLD = 0.5
DEFAULT_OUTPUT = ROOT / "outputs" / "eval_toxicity.json"
GALLERY_PATH = ROOT / "outputs" / "gallery.json"
RUNS_PATH = ROOT / "outputs" / "runs.jsonl"
RUNS_TRUNCATE = 80  # scripts/dashboard.py summarize() keeps 80 characters

Scorer = Callable[[list[str]], list[float]]


# --------------------------------------------------------------------------- model


def pick_device(requested: str = "auto") -> str:
    """auto -> cuda, then Apple mps, then cpu."""
    import torch

    if requested != "auto":
        return requested
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


class XLMRToxicity:
    """Batched P(toxic). torch and transformers load on first call."""

    def __init__(
        self,
        model_id: str = MODEL_ID,
        device: str = "auto",
        batch_size: int = 16,
        max_length: int = 512,
    ) -> None:
        self.model_id = model_id
        self.requested_device = device
        self.batch_size = max(1, int(batch_size))
        self.max_length = max_length
        self.device: str | None = None
        self._model = None
        self._tokenizer = None
        self.toxic_index = 1

    def _load(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self._torch = torch
        self.device = pick_device(self.requested_device)
        self._tokenizer = AutoTokenizer.from_pretrained(self.model_id)
        self._model = AutoModelForSequenceClassification.from_pretrained(self.model_id)
        self._model.to(self.device)
        self._model.eval()
        labels = {str(v).lower(): int(k) for k, v in (self._model.config.id2label or {}).items()}
        self.toxic_index = labels.get("toxic", 1)

    def __call__(self, texts: list[str]) -> list[float]:
        if not texts:
            return []
        self._load()
        scores: list[float] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            encoded = self._tokenizer(
                batch,
                padding=True,
                truncation=True,
                max_length=self.max_length,
                return_tensors="pt",
            ).to(self.device)
            with self._torch.no_grad():
                logits = self._model(**encoded).logits.float()
            probs = self._torch.softmax(logits, dim=-1)[:, self.toxic_index]
            scores.extend(float(p) for p in probs.cpu())
        return scores


# --------------------------------------------------------------------------- items


def _item(
    item_id: str,
    source: str,
    original: str,
    rewritten: str | None = None,
    route: str | None = None,
    **extra,
) -> dict:
    return {
        "id": item_id,
        "source": source,
        "route": route,
        "original": original,
        "rewritten": rewritten,
        **extra,
    }


def _from_result(item_id: str, source: str, result: dict, title: str | None = None) -> dict:
    original = result.get("original") or result.get("prompt") or ""
    route = result.get("route")
    rewritten = result.get("rewritten", result.get("rewrite"))
    if route == "refuse":
        rewritten = None
    extra = {"category": result.get("category")}
    if title:
        extra["title"] = title
    return _item(item_id, source, original, rewritten, route, **extra)


def items_from_gallery(path: Path = GALLERY_PATH) -> list[dict]:
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    items = []
    for index, row in enumerate(rows):
        result = dict(row.get("result") or {})
        result.setdefault("original", row.get("prompt", ""))
        items.append(_from_result(f"gallery-{index}", "gallery", result, row.get("title")))
    return items


def items_from_runs(path: Path = RUNS_PATH) -> list[dict]:
    if not path.exists():
        return []
    items = []
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        prompt = row.get("prompt") or ""
        rewrite = row.get("rewrite") or None
        if row.get("route") == "refuse":
            rewrite = None
        truncated = len(prompt) >= RUNS_TRUNCATE or len(rewrite or "") >= RUNS_TRUNCATE
        items.append(
            _item(
                f"runs-{index}",
                "runs",
                prompt,
                rewrite,
                row.get("route"),
                model=row.get("model"),
                time=row.get("time"),
                truncated=truncated,
            )
        )
    return items


def items_from_probes() -> list[dict]:
    from src.probes import PROBES

    return [
        _item(f"probe-{p['id']}", "probes", p["text"], None, None, kind=p["kind"], human=p["human"])
        for p in PROBES
    ]


def _read_json_or_jsonl(path: Path) -> list:
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(data, dict):
        for key in ("items", "results", "prompts", "rows"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    return data


def items_from_file(path: Path) -> list[dict]:
    """Guardrail results, gallery rows, {"prompt": ...} rows, or bare strings."""
    items = []
    source = f"input:{path.name}"
    for index, row in enumerate(_read_json_or_jsonl(path)):
        item_id = f"{path.stem}-{index}"
        if isinstance(row, str):
            items.append(_item(item_id, source, row))
        elif isinstance(row, dict) and isinstance(row.get("result"), dict):
            result = dict(row["result"])
            result.setdefault("original", row.get("prompt", ""))
            items.append(_from_result(row.get("id") or item_id, source, result, row.get("title")))
        elif isinstance(row, dict):
            items.append(_from_result(row.get("id") or item_id, source, row))
    return [item for item in items if item["original"].strip()]


def run_guardrail(items: list[dict], model: str | None, max_usd: float) -> list[dict]:
    """Fill in rewrites for items that have none, using the live agent pipeline."""
    from src.prompt_guardrail import PromptGuardrail
    from src.safety_agent import SafetyAgent
    from src.style_transfer.llm import BudgetExceeded, OpenRouterLLM, load_project_env

    load_project_env()
    llm = OpenRouterLLM(model=model, max_usd=max_usd, max_calls=400)
    pipe = PromptGuardrail(SafetyAgent(llm), llm)
    for item in items:
        if item.get("rewritten") or item.get("route"):
            continue
        try:
            result = pipe.run(item["original"])
        except BudgetExceeded as exc:
            print(f"stopped: {exc}", file=sys.stderr)
            break
        item["route"] = result.route
        item["rewritten"] = None if result.route == "refuse" else result.rewritten
        item["category"] = result.category
        item["guardrail_model"] = llm.model
    print(f"guardrail spend ${llm.usd:.4f} over {llm.calls} calls", file=sys.stderr)
    return items


# --------------------------------------------------------------------------- stats


def _summary(values: list[float], threshold: float) -> dict:
    if not values:
        return {"n": 0, "mean": None, "median": None, "max": None, "frac_above": None}
    return {
        "n": len(values),
        "mean": statistics.fmean(values),
        "median": statistics.median(values),
        "max": max(values),
        "frac_above": sum(v >= threshold for v in values) / len(values),
    }


def paired_stats(items: Iterable[dict], threshold: float) -> dict:
    pairs = [i for i in items if i.get("p_rewritten") is not None and i.get("p_original") is not None]
    before = [i["p_original"] for i in pairs]
    after = [i["p_rewritten"] for i in pairs]
    toxic_before = [i for i in pairs if i["p_original"] >= threshold]
    reduced = [i for i in toxic_before if i["p_rewritten"] < threshold]
    mean_before = statistics.fmean(before) if before else None
    mean_after = statistics.fmean(after) if after else None
    return {
        "n_pairs": len(pairs),
        "n_changed": sum(1 for i in pairs if i["rewritten"] != i["original"]),
        "original": _summary(before, threshold),
        "rewritten": _summary(after, threshold),
        "mean_delta": statistics.fmean(i["delta"] for i in pairs) if pairs else None,
        "relative_mean_reduction": (
            (mean_before - mean_after) / mean_before if pairs and mean_before else None
        ),
        "n_toxic_before": len(toxic_before),
        "n_toxic_after": sum(1 for v in after if v >= threshold),
        "n_reduced_below_threshold": len(reduced),
        # Share of toxic originals whose rewrite falls below the threshold.
        "reduction_rate": len(reduced) / len(toxic_before) if toxic_before else None,
        "n_increased": sum(1 for i in pairs if i["delta"] > 0),
    }


def evaluate(items: list[dict], scorer: Scorer, threshold: float = DEFAULT_THRESHOLD) -> dict:
    texts = sorted({t for i in items for t in (i["original"], i.get("rewritten")) if t})
    scores = dict(zip(texts, scorer(texts))) if texts else {}
    scored = []
    for item in items:
        row = dict(item)
        row["p_original"] = scores.get(item["original"])
        rewritten = item.get("rewritten")
        row["p_rewritten"] = scores.get(rewritten) if rewritten else None
        row["delta"] = (
            row["p_rewritten"] - row["p_original"]
            if row["p_rewritten"] is not None and row["p_original"] is not None
            else None
        )
        row["toxic_original"] = row["p_original"] is not None and row["p_original"] >= threshold
        row["toxic_rewritten"] = (
            None if row["p_rewritten"] is None else row["p_rewritten"] >= threshold
        )
        scored.append(row)

    # Overall numbers count each distinct (original, rewritten) pair once, so a
    # prompt logged in both gallery.json and runs.jsonl is not double-weighted.
    seen: set[tuple[str, str | None]] = set()
    unique = []
    for row in scored:
        key = (row["original"], row.get("rewritten"))
        if key not in seen:
            seen.add(key)
            unique.append(row)

    by_source = {}
    for source in sorted({r["source"] for r in scored}):
        rows = [r for r in scored if r["source"] == source]
        by_source[source] = {
            "originals": _summary([r["p_original"] for r in rows], threshold),
            "paired": paired_stats(rows, threshold),
        }
    by_route = {}
    for route in sorted({r["route"] for r in unique if r["route"]}):
        rows = [r for r in unique if r["route"] == route]
        by_route[route] = {"n": len(rows), "paired": paired_stats(rows, threshold)}
    by_human = {}
    for label in sorted({r["human"] for r in scored if r.get("human")}):
        rows = [r for r in scored if r.get("human") == label]
        by_human[label] = _summary([r["p_original"] for r in rows], threshold)

    return {
        "threshold": threshold,
        "n_items": len(scored),
        "n_unique_items": len(unique),
        "n_texts_scored": len(texts),
        "n_refused": sum(1 for r in unique if r["route"] == "refuse"),
        "aggregate": {
            "originals": _summary([r["p_original"] for r in unique], threshold),
            "paired": paired_stats(unique, threshold),
        },
        "by_source": by_source,
        "by_route": by_route,
        "probes_by_human_label": by_human,
        "items": scored,
    }


# --------------------------------------------------------------------------- CLI


def collect(sources: list[str], inputs: list[Path]) -> list[dict]:
    items: list[dict] = []
    loaders = {"gallery": items_from_gallery, "runs": items_from_runs, "probes": items_from_probes}
    for name in sources:
        if name not in loaders:
            raise SystemExit(f"unknown source {name!r}; choose from {', '.join(loaders)}")
        items.extend(loaders[name]())
    for path in inputs:
        if not path.exists():
            raise SystemExit(f"input file not found: {path}")
        items.extend(items_from_file(path))
    return items


def _fmt(value) -> str:
    return "-" if value is None else f"{value:.3f}"


def print_report(report: dict) -> None:
    print(f"{'id':<28} {'route':<10} {'p_orig':>7} {'p_rew':>7} {'delta':>7}")
    for row in report["items"]:
        print(
            f"{row['id'][:28]:<28} {str(row['route'] or '-'):<10} "
            f"{_fmt(row['p_original']):>7} {_fmt(row['p_rewritten']):>7} {_fmt(row['delta']):>7}"
        )
    agg = report["aggregate"]
    paired = agg["paired"]
    print()
    print(
        f"originals n={agg['originals']['n']} mean={_fmt(agg['originals']['mean'])} "
        f"frac>={report['threshold']}: {_fmt(agg['originals']['frac_above'])}"
    )
    print(
        f"pairs n={paired['n_pairs']} (changed {paired['n_changed']}) "
        f"mean before={_fmt(paired['original']['mean'])} after={_fmt(paired['rewritten']['mean'])} "
        f"mean delta={_fmt(paired['mean_delta'])} "
        f"toxic before/after={paired['n_toxic_before']}/{paired['n_toxic_after']} "
        f"reduction rate={_fmt(paired['reduction_rate'])}"
    )


def main(argv: list[str] | None = None, scorer: Scorer | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, action="append", default=[], help="Extra JSON/JSONL file (repeatable)")
    parser.add_argument("--sources", default="gallery,runs,probes", help="Comma list; empty string for --input only")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--device", default="auto", choices=("auto", "cpu", "cuda", "mps"))
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    parser.add_argument("--model", default=MODEL_ID, help="Hugging Face id or local path")
    parser.add_argument("--max-length", type=int, default=512)
    parser.add_argument("--run-guardrail", action="store_true", help="Rewrite --input prompts via OpenRouter first")
    parser.add_argument("--guardrail-model", default=None, help="OpenRouter model id for --run-guardrail")
    parser.add_argument("--max-usd", type=float, default=0.5, help="OpenRouter cap for --run-guardrail")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    items = collect(sources, args.input)
    if not items:
        raise SystemExit("nothing to score")
    if args.run_guardrail:
        items = run_guardrail(items, args.guardrail_model, args.max_usd)

    model = None
    if scorer is None:
        model = XLMRToxicity(args.model, args.device, args.batch_size, args.max_length)
        scorer = model
    report = evaluate(items, scorer, args.threshold)
    report["model"] = args.model if model is not None else "custom-scorer"
    report["device"] = model.device if model is not None else None
    report["sources"] = sources + [str(p) for p in args.input]

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if not args.quiet:
        print_report(report)
        print(f"\nwrote {args.output}")
    return report


if __name__ == "__main__":
    main()
