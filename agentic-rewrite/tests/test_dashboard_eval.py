"""Dashboard eval endpoint input checks. No server, no models, no network."""

from __future__ import annotations

import unittest

from scripts import dashboard
from eval import j_score


class EvalConfigTests(unittest.TestCase):
    def test_defaults(self):
        config = dashboard.eval_config({})
        self.assertEqual(config["runs"], 5)
        self.assertEqual(config["model"], dashboard.JUDGE_MODEL)
        self.assertEqual(config["sta_mode"], "soft")
        self.assertEqual(len(config["prompts"]), len(j_score.DEFAULT_PROMPTS))
        self.assertFalse(config["refusals_as_zero"])
        self.assertLessEqual(config["job_usd"], dashboard.EVAL_JOB_USD)

    def test_rejects_bad_input(self):
        for body in ({"runs": 0}, {"runs": dashboard.EVAL_MAX_RUNS + 1}, {"model": "nope"},
                     {"sta_mode": "x"}, {"prompts": "text"}, {"prompts": ["a"] * (dashboard.EVAL_MAX_PROMPTS + 1)},
                     {"prompts": ["x" * 1001]}):
            with self.subTest(body=str(body)[:40]):
                with self.assertRaises(ValueError):
                    dashboard.eval_config(body)

    def test_job_cap_is_bounded(self):
        self.assertEqual(dashboard.eval_config({"max_usd": 100})["job_usd"], dashboard.EVAL_JOB_USD * 2)


if __name__ == "__main__":
    unittest.main()
