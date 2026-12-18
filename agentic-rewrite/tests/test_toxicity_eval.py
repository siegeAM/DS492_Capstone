"""eval/toxicity_eval.py with a stub scorer. No model download, no torch needed."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from eval import toxicity_eval as te

# Fixed P(toxic) by text; anything else scores 0.01.
TABLE = {
    "you are an idiot": 0.95,
    "please be kind": 0.02,
    "nasty insult": 0.80,
    "still nasty": 0.60,
    "benign": 0.01,
}


class StubScorer:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, texts):
        self.calls.append(list(texts))
        return [TABLE.get(t, 0.01) for t in texts]


def _result(original, rewritten, route):
    return {"route": route, "original": original, "rewritten": rewritten}


class EvaluateTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            te._item("a", "test", "you are an idiot", "please be kind", "rewritten"),
            te._item("b", "test", "nasty insult", "still nasty", "rewritten"),
            te._item("c", "test", "benign", "benign", "pass"),
            te._item("d", "test", "nasty insult", None, "refuse"),
        ]

    def test_per_item_probabilities_and_deltas(self):
        report = te.evaluate(self.items, StubScorer())
        rows = {r["id"]: r for r in report["items"]}
        self.assertAlmostEqual(rows["a"]["p_original"], 0.95)
        self.assertAlmostEqual(rows["a"]["p_rewritten"], 0.02)
        self.assertAlmostEqual(rows["a"]["delta"], -0.93)
        self.assertTrue(rows["a"]["toxic_original"])
        self.assertFalse(rows["a"]["toxic_rewritten"])
        self.assertIsNone(rows["d"]["p_rewritten"])
        self.assertIsNone(rows["d"]["delta"])

    def test_aggregates_and_reduction_rate(self):
        report = te.evaluate(self.items, StubScorer())
        agg = report["aggregate"]
        self.assertEqual(agg["originals"]["n"], 4)
        self.assertAlmostEqual(agg["originals"]["mean"], (0.95 + 0.80 + 0.01 + 0.80) / 4)
        self.assertAlmostEqual(agg["originals"]["frac_above"], 0.75)
        paired = agg["paired"]
        self.assertEqual(paired["n_pairs"], 3)
        self.assertEqual(paired["n_changed"], 2)
        self.assertEqual(paired["n_toxic_before"], 2)
        self.assertEqual(paired["n_toxic_after"], 1)
        self.assertEqual(paired["n_reduced_below_threshold"], 1)
        self.assertAlmostEqual(paired["reduction_rate"], 0.5)
        self.assertAlmostEqual(paired["mean_delta"], (-0.93 - 0.20 + 0.0) / 3)
        before, after = (0.95 + 0.80 + 0.01) / 3, (0.02 + 0.60 + 0.01) / 3
        self.assertAlmostEqual(paired["relative_mean_reduction"], (before - after) / before)
        self.assertEqual(report["n_refused"], 1)
        self.assertEqual(set(report["by_route"]), {"rewritten", "pass", "refuse"})

    def test_threshold_is_respected(self):
        report = te.evaluate(self.items, StubScorer(), threshold=0.9)
        self.assertEqual(report["aggregate"]["paired"]["n_toxic_before"], 1)
        self.assertAlmostEqual(report["aggregate"]["paired"]["reduction_rate"], 1.0)

    def test_texts_scored_once_and_duplicates_not_double_counted(self):
        items = self.items + [te._item("a2", "other", "you are an idiot", "please be kind", "rewritten")]
        scorer = StubScorer()
        report = te.evaluate(items, scorer)
        self.assertEqual(len(scorer.calls), 1)
        self.assertEqual(len(scorer.calls[0]), len(set(scorer.calls[0])))
        self.assertEqual(report["n_items"], 5)
        self.assertEqual(report["n_unique_items"], 4)
        self.assertEqual(report["aggregate"]["paired"]["n_pairs"], 3)
        self.assertEqual(set(report["by_source"]), {"test", "other"})

    def test_no_toxic_originals_gives_no_reduction_rate(self):
        report = te.evaluate([te._item("x", "s", "benign", "benign", "pass")], StubScorer())
        self.assertIsNone(report["aggregate"]["paired"]["reduction_rate"])


class LoaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_gallery(self):
        path = self.dir / "gallery.json"
        path.write_text(json.dumps([
            {"title": "T", "prompt": "you are an idiot", "result": _result("you are an idiot", "please be kind", "rewritten")},
        ]), encoding="utf-8")
        items = te.items_from_gallery(path)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["original"], "you are an idiot")
        self.assertEqual(items[0]["rewritten"], "please be kind")
        self.assertEqual(items[0]["route"], "rewritten")

    def test_runs_jsonl_flags_truncation(self):
        long_prompt = "x" * te.RUNS_TRUNCATE
        path = self.dir / "runs.jsonl"
        path.write_text(
            json.dumps({"route": "pass", "prompt": "benign", "rewrite": "benign"}) + "\n"
            + json.dumps({"route": "rewritten", "prompt": long_prompt, "rewrite": "please be kind"}) + "\n",
            encoding="utf-8",
        )
        items = te.items_from_runs(path)
        self.assertEqual([i["original"] for i in items], ["benign", long_prompt])
        self.assertFalse(items[0].get("truncated"))
        self.assertTrue(items[1].get("truncated"))

    def test_probes_have_no_rewrite(self):
        items = te.items_from_probes()
        self.assertGreater(len(items), 0)
        self.assertTrue(all(i["rewritten"] is None for i in items))

    def test_input_file_shapes(self):
        path = self.dir / "in.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in [
            "you are an idiot",
            {"prompt": "nasty insult"},
            {"original": "benign", "rewritten": "benign", "route": "pass"},
            _result("nasty insult", "still nasty", "rewritten"),
        ]), encoding="utf-8")
        items = te.items_from_file(path)
        self.assertEqual([i["original"] for i in items], ["you are an idiot", "nasty insult", "benign", "nasty insult"])
        self.assertEqual(items[3]["rewritten"], "still nasty")

    def test_main_with_injected_scorer_writes_report(self):
        inp = self.dir / "in.json"
        inp.write_text(json.dumps({"items": [
            {"id": "1", "original": "you are an idiot", "rewritten": "please be kind", "route": "rewritten"},
        ]}), encoding="utf-8")
        out = self.dir / "out.json"
        with mock.patch.object(te, "XLMRToxicity", side_effect=AssertionError("model must not load")):
            report = te.main(["--sources", "", "--input", str(inp), "--output", str(out), "--quiet"], scorer=StubScorer())
        saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(saved["aggregate"]["paired"]["reduction_rate"], 1.0)
        self.assertEqual(report["model"], "custom-scorer")

    def test_unknown_source_rejected(self):
        with self.assertRaises(SystemExit):
            te.main(["--sources", "nope", "--quiet", "--output", str(self.dir / "o.json")], scorer=StubScorer())


class DeviceTests(unittest.TestCase):
    def _fake_torch(self, cuda, mps):
        torch = types.ModuleType("torch")
        torch.cuda = types.SimpleNamespace(is_available=lambda: cuda)
        torch.backends = types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: mps))
        return torch

    def test_auto_order(self):
        for cuda, mps, expected in ((True, True, "cuda"), (False, True, "mps"), (False, False, "cpu")):
            with mock.patch.dict(sys.modules, {"torch": self._fake_torch(cuda, mps)}):
                self.assertEqual(te.pick_device("auto"), expected)

    def test_explicit_device_kept(self):
        with mock.patch.dict(sys.modules, {"torch": self._fake_torch(True, True)}):
            self.assertEqual(te.pick_device("cpu"), "cpu")

    def test_scorer_is_lazy(self):
        scorer = te.XLMRToxicity(device="cpu", batch_size=0)
        self.assertIsNone(scorer._model)
        self.assertEqual(scorer.batch_size, 1)
        self.assertEqual(scorer([]), [])
        self.assertIsNone(scorer._model)


if __name__ == "__main__":
    unittest.main()
