"""chrF against Popović (2015) with sacreBLEU 2.x conventions.

Orders 1..n, spaces removed, F of averaged P and R over the orders both
sides can form (effective order). Default beta is 2, as in sacreBLEU.
"""

from __future__ import annotations

import unittest

from src.style_transfer.metrics import chrf, chrf3, corpus_chrf


class ChrFTests(unittest.TestCase):
    def test_identical_is_one(self):
        text = "This is an example."
        self.assertAlmostEqual(chrf(text, text), 1.0)
        self.assertAlmostEqual(chrf3(text, text), 1.0)
        # Orders the string is too short to form are omitted, not scored as zero.
        self.assertAlmostEqual(chrf("ab", "ab"), 1.0)

    def test_empty_hypothesis_is_zero(self):
        self.assertEqual(chrf("", "hello"), 0.0)
        self.assertEqual(chrf3("", "hello"), 0.0)

    def test_spaces_are_not_characters(self):
        self.assertAlmostEqual(chrf("a b", "ab"), 1.0)
        self.assertAlmostEqual(chrf("ab.", "ab"), chrf("ab.", "ab"))
        self.assertLess(chrf("ab.", "ab"), 1.0)

    def test_case_is_kept(self):
        self.assertLess(chrf("Cat", "cat"), 1.0)

    def test_f1_matches_hand_count(self):
        # Orders 1 and 2 only. hyp "ab" vs ref "a".
        # n=1: overlap 1, hyp 2, ref 1 -> P=0.5, R=1
        # n=2: the reference has no bigram, so the order drops out (sacreBLEU
        #      zeroes the hyp count and skips orders with an empty side).
        # P̄=0.5, R̄=1, F1 = 2*0.5*1/(0.5+1) = 2/3
        self.assertAlmostEqual(chrf("ab", "a", max_n=2, beta=1.0), 2.0 / 3.0)

    def test_beta_three_weights_recall(self):
        # Same counts as above. F3 = (1+9)*0.5*1 / (9*0.5 + 1) = 5/5.5
        self.assertAlmostEqual(chrf("ab", "a", max_n=2, beta=3.0), 5.0 / 5.5)
        # Recall > precision here, so a larger beta gives a higher score.
        self.assertGreater(chrf3("ab", "a", max_n=2), chrf("ab", "a", max_n=2))
        self.assertGreater(chrf("ab", "a", max_n=2), chrf("ab", "a", max_n=2, beta=1.0))

    def test_default_beta_is_two(self):
        self.assertAlmostEqual(chrf("ab", "a", max_n=2), chrf("ab", "a", max_n=2, beta=2.0))
        # F2 = 5*0.5*1 / (4*0.5 + 1) = 2.5/3
        self.assertAlmostEqual(chrf("ab", "a", max_n=2), 2.5 / 3.0)

    def test_corpus_pools_counts(self):
        # Two copies of the hand example must match the sentence score.
        score = chrf("ab", "a", max_n=2)
        self.assertAlmostEqual(corpus_chrf(["ab", "ab"], ["a", "a"], max_n=2), score)

    def test_rejects_bad_arguments(self):
        with self.assertRaises(ValueError):
            chrf("a", "a", max_n=0)
        with self.assertRaises(ValueError):
            chrf("a", "a", beta=0)
        with self.assertRaises(ValueError):
            corpus_chrf(["a"], ["a", "b"])
        with self.assertRaises(ValueError):
            chrf("a", "a", word_order=-1)


if __name__ == "__main__":
    unittest.main()
