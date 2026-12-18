"""chrF / chrF++ parity with sacreBLEU 2.x.

The expected numbers were produced once with sacrebleu.metrics.CHRF() and
CHRF(word_order=2) and are hardcoded here, so sacreBLEU is not needed to run
the tests. sacreBLEU reports 0-100; the library returns 0-1.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from eval import chrf_eval
from src.style_transfer.metrics import chrf, chrf_pp, corpus_chrf, corpus_chrf_pp

# (hypothesis, references, sacreBLEU chrF2, sacreBLEU chrF++)
CASES = [
    ("The flight to Boston does not leave until 6:15.", ["The flight to Boston leaves at 6:15."], 67.3472, 66.2008),
    ("ab", ["a"], 83.3333, 41.6667),
    ("ab", ["abcdefg"], 26.7606, 17.8404),
    ("Cat", ["cat"], 38.8889, 29.1667),
    ("a b", ["ab"], 100.0, 66.6667),
    ("", ["hello"], 0.0, 0.0),
    ("hello", [""], 0.0, 0.0),
    ("The cat sat on the mat.", ["The cat is on the mat.", "A cat sat on the mat."], 89.7763, 88.5167),
    (
        "Across the street, an apple tree does stand, its apples, oh so great, do grace the land.",
        ["Across the road there stands an apple tree whose apples are so great."],
        50.9375,
        48.9156,
    ),
    ("(hi) there, friend!", ["hi there friend"], 53.334, 47.1198),
    ("Ünïcödé façade — naïve café", ["Unicode facade - naive cafe"], 22.6486, 16.9865),
    ("Good friend, the hour grows late.", ["Good friend, the hour grows late."], 100.0, 100.0),
    ("x", ["y"], 0.0, 0.0),
    (
        "I am writing to confirm our meeting on Tuesday.",
        ["I'm writing to confirm the Tuesday meeting.", "Confirming our meeting on Tuesday."],
        74.4509,
        73.8405,
    ),
]
# Corpus over all CASES, first reference only.
CORPUS_CHRF = 59.475814926257385
CORPUS_CHRF_PP = 57.45709402189615


class SacreBleuParityTests(unittest.TestCase):
    def test_sentence_chrf(self):
        for hyp, refs, expected, _ in CASES:
            with self.subTest(hyp=hyp):
                self.assertAlmostEqual(100 * chrf(hyp, refs), expected, places=3)

    def test_sentence_chrf_pp(self):
        for hyp, refs, _, expected in CASES:
            with self.subTest(hyp=hyp):
                self.assertAlmostEqual(100 * chrf_pp(hyp, refs), expected, places=3)
                self.assertAlmostEqual(chrf_pp(hyp, refs), chrf(hyp, refs, word_order=2))

    def test_corpus(self):
        hyps = [c[0] for c in CASES]
        refs = [c[1][0] for c in CASES]
        self.assertAlmostEqual(100 * corpus_chrf(hyps, refs), CORPUS_CHRF, places=9)
        self.assertAlmostEqual(100 * corpus_chrf_pp(hyps, refs), CORPUS_CHRF_PP, places=9)

    def test_multi_reference_picks_best(self):
        hyp = "The cat sat on the mat."
        both = chrf(hyp, ["The cat is on the mat.", "A cat sat on the mat."])
        self.assertAlmostEqual(both, max(chrf(hyp, "The cat is on the mat."), chrf(hyp, "A cat sat on the mat.")))

    def test_corpus_is_not_mean_of_sentences(self):
        hyps, refs = ["ab", "abcdefgh"], ["a", "abcdefgh"]
        mean = (chrf(hyps[0], refs[0]) + chrf(hyps[1], refs[1])) / 2
        self.assertNotAlmostEqual(corpus_chrf(hyps, refs), mean)


class ChrfEvalCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_tsv_hyps_and_refs_with_multiple_references(self):
        (self.dir / "h.tsv").write_text("a\tThe cat sat on the mat.\nb\tx\n", encoding="utf-8")
        (self.dir / "r.tsv").write_text("b\ty\na\tThe cat is on the mat.\tA cat sat on the mat.\n", encoding="utf-8")
        out = self.dir / "o.json"
        report = chrf_eval.main(["--hyps", str(self.dir / "h.tsv"), "--refs", str(self.dir / "r.tsv"), "--output", str(out), "--quiet"])
        by_id = {s["id"]: s for s in report["sentences"]}
        self.assertAlmostEqual(by_id["a"]["chrf"], 89.7763, places=3)
        self.assertAlmostEqual(by_id["a"]["chrf_pp"], 88.5167, places=3)
        self.assertEqual(by_id["b"]["chrf"], 0.0)
        self.assertEqual(report["corpus"]["n"], 2)
        self.assertTrue(out.exists())

    def test_positional_plain_lines(self):
        (self.dir / "h.txt").write_text("ab\nCat\n", encoding="utf-8")
        (self.dir / "r.txt").write_text("a\ncat\n", encoding="utf-8")
        report = chrf_eval.main(["--hyps", str(self.dir / "h.txt"), "--refs", str(self.dir / "r.txt"), "--output", str(self.dir / "o.json"), "--quiet"])
        scores = [round(s["chrf"], 4) for s in report["sentences"]]
        self.assertEqual(scores, [83.3333, 38.8889])

    def test_jsonl_pairs(self):
        rows = [
            {"id": "1", "hypothesis": "ab", "references": ["a"]},
            {"id": "2", "hyp": "Cat", "reference": "cat"},
            {"id": "3", "hypothesis": "no reference"},
        ]
        path = self.dir / "p.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        report = chrf_eval.main(["--pairs", str(path), "--output", str(self.dir / "o.json"), "--quiet"])
        self.assertEqual(report["corpus"]["n"], 2)
        self.assertEqual([u["id"] for u in report["unmatched"]], ["3"])

    def test_style_transfer_paper_vs_checker(self):
        outputs = [
            {"task": "t1", "mode": "paper", "style": "poetry", "source": "src one", "output": "ab"},
            {"task": "t1", "mode": "checker", "style": "poetry", "source": "src one", "output": "a"},
            {"task": None, "mode": "paper", "style": "negative", "source": "Src  Two", "output": "Cat"},
            {"task": None, "mode": "checker", "style": "negative", "source": "Src  Two", "output": "cat"},
            {"task": "t3", "mode": "paper", "style": "x", "source": "unmatched", "output": "z"},
        ]
        refs = {"references": [
            {"task": "t1", "references": ["a"]},
            {"style": "negative", "source": "src two", "references": ["cat"]},
        ]}
        st, rf = self.dir / "st.json", self.dir / "refs.json"
        st.write_text(json.dumps(outputs), encoding="utf-8")
        rf.write_text(json.dumps(refs), encoding="utf-8")
        report = chrf_eval.main(["--style-transfer", str(st), "--refs", str(rf), "--output", str(self.dir / "o.json"), "--quiet"])
        self.assertEqual(set(report["by_mode"]), {"paper", "checker"})
        self.assertEqual(report["by_mode"]["checker"]["chrf"], 100.0)
        self.assertEqual(len(report["unmatched"]), 1)
        table = {(r["task"], r["style"]): r for r in report["paper_vs_checker"]}
        self.assertAlmostEqual(table[("t1", "poetry")]["paper_chrf"], 83.3333, places=3)
        self.assertAlmostEqual(table[("t1", "poetry")]["checker_minus_paper_chrf"], 100 - 83.33333333, places=4)

    def test_example_reference_file_loads(self):
        root = Path(__file__).resolve().parents[1]
        refs = chrf_eval.parse_references(chrf_eval.read_records(root / "eval" / "data" / "style_refs_example.json"))
        self.assertEqual({r["task"] for r in refs}, {"poetry-flight", "negative-apples"})


if __name__ == "__main__":
    unittest.main()
