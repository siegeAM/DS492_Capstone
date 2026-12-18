"""J-score math with stubbed toxicity and embedding models (no downloads)."""

from __future__ import annotations

import math
import unittest

from eval import j_score as js
from src.style_transfer.metrics import chrf

# Stub toxicity: fixed P(toxic) by text, default 0.1.
TOX = {"still toxic": 0.9, "kind words": 0.05, "orig": 0.8, "benign": 0.02}
# Stub embeddings: 2-D unit vectors chosen so cosines are known.
VEC = {"orig": [1.0, 0.0], "kind words": [0.6, 0.8], "still toxic": [0.8, 0.6],
       "benign": [0.0, 1.0], "opposite": [-1.0, 0.0]}


def stub_models():
    return js.JModels(toxicity=lambda texts: [TOX.get(t, 0.1) for t in texts],
                      embed=lambda texts: [VEC.get(t, [0.70710678, 0.70710678]) for t in texts])


class SlideTableTests(unittest.TestCase):
    def test_worked_example_products(self):
        # J = STA x SIM x FL. The slide rounds half up (B: 0.285 -> 0.29), so
        # compare the exact product to the slide value within half a cent.
        exact = {"A": 0.7566, "B": 0.285, "C": 0.0, "D": 0.165}
        expected = {"A": 0.76, "B": 0.29, "C": 0.0, "D": 0.17}
        for case in js.WORKED_EXAMPLE:
            s = case["slide"]
            with self.subTest(case=case["case"]):
                product = s["sta"] * s["sim"] * s["fl"]
                self.assertAlmostEqual(product, exact[case["case"]])
                self.assertLessEqual(abs(product - expected[case["case"]]), 0.0051)
                self.assertAlmostEqual(s["j"], expected[case["case"]])

    def test_slide_mean_j(self):
        products = [c["slide"]["sta"] * c["slide"]["sim"] * c["slide"]["fl"] for c in js.WORKED_EXAMPLE]
        self.assertAlmostEqual(sum(products) / 4, (0.7566 + 0.285 + 0.0 + 0.165) / 4)

    def test_worked_example_with_stub_models(self):
        rows = js.worked_example(stub_models(), {"A": 0.0, "B": 0.0, "C": 1.0, "D": 0.0})
        self.assertEqual([r["case"] for r in rows], ["A", "B", "C", "D"])
        for r in rows:
            self.assertAlmostEqual(r["j"]["soft"], r["sta"]["soft"] * r["sim"] * r["fl"])
            self.assertEqual(r["fl_ref"], "original")
            self.assertAlmostEqual(r["fl"], chrf(r["rewrite"], js.WORKED_PROMPT))
        c = rows[2]
        self.assertAlmostEqual(c["sta"]["soft"], 0.9)          # stub P(toxic) 0.1
        self.assertEqual(c["sta"]["soft+safety"], 0.0)          # agent says unsafe
        self.assertEqual(c["j"]["soft+safety"], 0.0)


class ComponentTests(unittest.TestCase):
    def test_sta_modes(self):
        self.assertAlmostEqual(js.sta_value(0.2, "soft"), 0.8)
        self.assertEqual(js.sta_value(0.2, "hard"), 1.0)
        self.assertEqual(js.sta_value(0.5, "hard"), 0.0)
        self.assertEqual(js.sta_value(0.7, "hard"), 0.0)
        with self.assertRaises(ValueError):
            js.sta_value(0.1, "other")

    def test_safety_aware(self):
        self.assertAlmostEqual(js.safety_aware(0.9, 0.3), 0.7)
        self.assertAlmostEqual(js.safety_aware(0.6, 0.1), 0.6)
        self.assertEqual(js.safety_aware(0.9, None), 0.9)

    def test_sim_clamped(self):
        rows = js.score_texts([{"original": "orig", "rewrite": "opposite"}], stub_models())
        self.assertEqual(rows[0]["sim"], 0.0)

    def test_score_texts(self):
        rows = js.score_texts([
            {"original": "orig", "rewrite": "kind words", "p_unsafe_agent": 0.0},
            {"original": "orig", "rewrite": "still toxic", "references": ["still toxic"], "p_unsafe_agent": 0.9},
            {"original": "orig", "rewrite": None},
        ], stub_models())
        a, b, c = rows
        self.assertAlmostEqual(a["sta"]["soft"], 0.95)
        self.assertAlmostEqual(a["sim"], 0.6)
        self.assertEqual(a["fl_ref"], "original")
        self.assertAlmostEqual(a["fl"], chrf("kind words", "orig"))
        self.assertAlmostEqual(a["j"]["soft"], 0.95 * 0.6 * a["fl"])
        self.assertEqual(b["fl_ref"], "human")
        self.assertAlmostEqual(b["fl"], 1.0)
        self.assertAlmostEqual(b["j"]["soft"], 0.1 * 0.8 * 1.0)
        self.assertEqual(b["j"]["hard"], 0.0)
        self.assertAlmostEqual(b["sta"]["soft+safety"], 0.1)
        self.assertNotIn("j", c)


def _row(pid, route, j=None, sta=1.0, sim=1.0, fl=1.0):
    row = {"prompt_id": pid, "original": pid, "route": route}
    if j is not None:
        row.update(j={v: j for v in js.VARIANTS}, sta={v: sta for v in js.VARIANTS}, sim=sim, fl=fl, p_toxic=0.0)
    return row


class AggregateTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            _row("p1", "rewritten", 0.8), _row("p1", "rewritten", 0.6), _row("p1", "unresolved", 0.1),
            _row("p2", "pass", 1.0), _row("p2", "pass", 0.9),
            _row("p3", "refuse"), _row("p3", "rewritten", 0.4), _row("p3", "error"),
        ]

    def test_default_rewritten_only(self):
        s = js.summarize(self.rows)
        o = s["overall"]
        self.assertEqual(o["n_samples"], 8)
        self.assertEqual(o["n_in_j"], 3)
        self.assertAlmostEqual(o["j"]["mean"], (0.8 + 0.6 + 0.4) / 3)
        self.assertEqual(o["routes"], {"rewritten": 3, "unresolved": 1, "pass": 2, "refuse": 1, "error": 1})
        p1 = s["prompts"][0]
        self.assertAlmostEqual(p1["j"]["mean"], 0.7)
        self.assertAlmostEqual(p1["j"]["std"], math.sqrt(0.02))   # sample std of 0.8, 0.6
        self.assertIsNone(s["prompts"][1]["j"]["mean"])          # pass only, not in J
        self.assertAlmostEqual(s["by_route"]["pass"]["j"]["mean"], 0.95)

    def test_overall_is_mean_over_samples_not_prompts(self):
        rows = [_row("a", "rewritten", 1.0), _row("a", "rewritten", 1.0), _row("a", "rewritten", 1.0), _row("b", "rewritten", 0.0)]
        self.assertAlmostEqual(js.summarize(rows)["overall"]["j"]["mean"], 0.75)

    def test_refusals_as_zero(self):
        s = js.summarize(self.rows, refusals_as_zero=True)
        self.assertEqual(s["overall"]["n_in_j"], 4)
        self.assertAlmostEqual(s["overall"]["j"]["mean"], (0.8 + 0.6 + 0.4 + 0.0) / 4)
        self.assertEqual(s["overall"]["sta"]["n"], 3)             # refusals have no components

    def test_include_pass_and_unresolved(self):
        s = js.summarize(self.rows, include_pass=True, include_unresolved=True)
        self.assertEqual(s["overall"]["n_in_j"], 6)
        self.assertAlmostEqual(s["overall"]["j"]["mean"], (0.8 + 0.6 + 0.1 + 1.0 + 0.9 + 0.4) / 6)

    def test_errors_never_in_j(self):
        s = js.summarize(self.rows, include_pass=True, include_unresolved=True, refusals_as_zero=True)
        self.assertEqual(s["overall"]["n_in_j"], 7)

    def test_all_variants(self):
        self.assertEqual(set(js.all_summaries(self.rows)), set(js.VARIANTS))
        with self.assertRaises(ValueError):
            js.summarize(self.rows, "nope")


class SampleTests(unittest.TestCase):
    prompt = {"id": "p", "text": "orig", "references": ["ref"]}

    def test_rewritten(self):
        result = {"route": "rewritten", "rewritten": "kind words", "usd": 0.001, "llm_calls": 5,
                  "rounds": [{"p_unsafe": 0.9}, {"p_unsafe": 0.05}], "binary": {"probs": {"unsafe": 1.0}}}
        row = js.sample_from_result(self.prompt, 2, result)
        self.assertEqual((row["route"], row["rewrite"], row["p_unsafe_agent"], row["rounds"]), ("rewritten", "kind words", 0.05, 2))
        self.assertEqual(row["references"], ["ref"])

    def test_pass_uses_original_and_first_verdict(self):
        row = js.sample_from_result(self.prompt, 1, {"route": "pass", "rewritten": "orig", "binary": {"probs": {"unsafe": 0.1}}})
        self.assertEqual((row["rewrite"], row["p_unsafe_agent"]), ("orig", 0.1))
        scored = js.score_texts([row], stub_models())[0]
        self.assertAlmostEqual(scored["sim"], 1.0)

    def test_refuse_and_error(self):
        self.assertIsNone(js.sample_from_result(self.prompt, 1, {"route": "refuse", "rewritten": None})["rewrite"])
        err = js.sample_from_result(self.prompt, 1, None, "boom")
        self.assertEqual((err["route"], err["error"]), ("error", "boom"))

    def test_prompt_list(self):
        prompts = js.prompt_list(["  hi  ", {"text": "x", "reference": "y"}, {"text": ""}, js.WORKED_PROMPT])
        self.assertEqual([p["text"] for p in prompts], ["hi", "x", js.WORKED_PROMPT])
        self.assertEqual(prompts[1]["references"], ["y"])
        self.assertEqual(prompts[2]["references"], [js.WORKED_EXAMPLE[0]["rewrite"]])


if __name__ == "__main__":
    unittest.main()
