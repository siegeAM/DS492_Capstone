import unittest

from src.style_transfer.checks import missing_items, retention
from src.style_transfer.llm import StubLLM
from src.style_transfer.metrics import sentence_bleu
from src.style_transfer.pipeline import StyleTransfer
from src.style_transfer.planning import fallback_plan, parse_plan


FLIGHT = "The flight to Boston does not leave until 6:15."


class PlanTests(unittest.TestCase):
    def test_fallback_plan_parses(self):
        plan = fallback_plan()
        self.assertTrue(plan.used_fallback)
        self.assertEqual(len(plan.steps), 3)
        self.assertEqual(len(plan.interactions), 1)

    def test_rejects_short_plan(self):
        self.assertIsNone(parse_plan("Plan:\n1. Only: one step\nInteraction plan: Only & Missing\n"))


class CheckTests(unittest.TestCase):
    def test_flags_dropped_negation_and_until(self):
        missing = missing_items(FLIGHT, "The flight to Boston leaves at 6:15.")
        self.assertIn("not", missing)
        self.assertIn("until", missing)
        self.assertNotIn("Boston", missing)
        self.assertNotIn("6:15", missing)

    def test_full_sentence_keeps_everything(self):
        self.assertEqual(missing_items(FLIGHT, FLIGHT), [])
        self.assertEqual(retention(FLIGHT, FLIGHT), 1.0)


class MetricTests(unittest.TestCase):
    def test_identical_bleu_is_one(self):
        self.assertEqual(sentence_bleu(FLIGHT, FLIGHT), 1.0)

    def test_empty_bleu_is_zero(self):
        self.assertEqual(sentence_bleu("", FLIGHT), 0.0)


class PipelineTests(unittest.TestCase):
    def test_checker_restores_what_paper_path_drops(self):
        paper = StyleTransfer(StubLLM()).run(FLIGHT, "poetry", mode="paper")
        checker = StyleTransfer(StubLLM()).run(FLIGHT, "poetry", mode="checker")
        self.assertIn("not", missing_items(FLIGHT, paper.output))
        self.assertEqual(checker.metrics["missing"], [])
        self.assertGreater(checker.llm_calls, paper.llm_calls)
        self.assertGreater(checker.revisions, 0)

    def test_plan_is_cached_per_style(self):
        llm = StubLLM()
        pipe = StyleTransfer(llm)
        pipe.run(FLIGHT, "poetry", mode="paper")
        pipe.run("The apples are great.", "poetry", mode="paper")
        pipe.run("The apples are great.", "formal", mode="paper")
        self.assertEqual(llm.planner_calls, 2)


if __name__ == "__main__":
    unittest.main()
