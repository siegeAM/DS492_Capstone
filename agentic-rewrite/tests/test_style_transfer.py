"""Control-flow tests. These do not call OpenRouter or the guardrail."""

from __future__ import annotations

import unittest

from src.style_transfer.checks import missing_items, must_keep, retention
from src.style_transfer.llm import StubLLM
from src.style_transfer.metrics import sentence_bleu
from src.style_transfer.pipeline import StyleTransfer
from src.style_transfer.planning import FALLBACK_RAW, fallback_plan, parse_plan

SOURCE = "The flight to Boston does not leave until 6:15."


class PlanTests(unittest.TestCase):
    def test_fallback_plan_parses(self):
        plan = parse_plan(FALLBACK_RAW)
        self.assertIsNotNone(plan)
        self.assertEqual(len(plan.steps), 3)
        self.assertEqual(plan.interactions[0].left, "Core Message")
        self.assertFalse(plan.used_fallback)

    def test_garbage_uses_fallback(self):
        self.assertIsNone(parse_plan("just rewrite it"))
        plan = fallback_plan()
        self.assertTrue(plan.used_fallback)
        self.assertGreaterEqual(len(plan.steps), 3)


class CheckTests(unittest.TestCase):
    def test_flags_dropped_negation_and_time_constraint(self):
        output = "The flight to Boston leaves at 6:15."
        missing = missing_items(SOURCE, output)
        self.assertIn("not", missing)
        self.assertIn("until", missing)
        self.assertNotIn("6:15", missing)
        self.assertNotIn("Boston", missing)
        self.assertLess(retention(SOURCE, output), 1.0)

    def test_complete_sentence_keeps_everything(self):
        self.assertEqual(missing_items(SOURCE, SOURCE), [])
        self.assertEqual(retention(SOURCE, SOURCE), 1.0)
        self.assertIn("Boston", must_keep(SOURCE))
        self.assertIn("6:15", must_keep(SOURCE))


class MetricTests(unittest.TestCase):
    def test_identical_bleu_is_one(self):
        self.assertAlmostEqual(sentence_bleu(SOURCE, SOURCE), 1.0)

    def test_empty_bleu_is_zero(self):
        self.assertEqual(sentence_bleu("", "hello there"), 0.0)


class PipelineTests(unittest.TestCase):
    def test_checker_restores_what_paper_path_drops(self):
        system = StyleTransfer(StubLLM())
        paper = system.run(SOURCE, "poetry", mode="paper")
        checker = system.run(SOURCE, "poetry", mode="checker")

        self.assertNotIn("not", paper.output.lower().split())
        self.assertNotIn("until", paper.output.lower().split())
        self.assertIn("not", checker.output.lower())
        self.assertIn("until", checker.output.lower())
        self.assertEqual(checker.metrics["missing"], [])
        self.assertGreater(checker.llm_calls, paper.llm_calls)
        self.assertGreater(checker.metrics["retention"], paper.metrics["retention"])

    def test_plan_is_cached_per_style(self):
        llm = StubLLM()
        system = StyleTransfer(llm)
        system.run(SOURCE, "poetry", mode="paper")
        system.run("The apples on it are so great.", "poetry", mode="paper")
        system.run("The apples on it are so great.", "negative", mode="paper")
        self.assertEqual(llm.planner_calls, 2)

    def test_unparseable_plan_still_finishes(self):
        class BadPlanner(StubLLM):
            def _complete(self, prompt: str) -> tuple[str, dict]:
                if "create an abstract plan" in prompt:
                    self.planner_calls += 1
                    return "just do it", {"prompt_tokens": 1, "completion_tokens": 1, "usd": 0.0}
                return super()._complete(prompt)

        result = StyleTransfer(BadPlanner()).run(SOURCE, "poetry", mode="paper")
        self.assertTrue(result.plan_fallback)
        self.assertTrue(result.output)


if __name__ == "__main__":
    unittest.main()
