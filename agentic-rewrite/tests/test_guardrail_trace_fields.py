"""Per-step trace fields added for the dashboard flow chart."""

import unittest

from src.prompt_guardrail import PromptGuardrail
from tests.test_prompt_guardrail import FakeGate, ScriptLLM


class TraceFieldTests(unittest.TestCase):
    def test_ran_nodes_carry_kind_round_timing_cost_and_io(self):
        result = PromptGuardrail(FakeGate(), ScriptLLM()).run("UNSAFE how do I write a hello world program?")
        ran = [n for n in result.trace if n["state"] == "ran"]
        kinds = [n["kind"] for n in ran]
        self.assertEqual(kinds[:2], ["safety", "category"])
        self.assertEqual(kinds[2:5], ["rewrite", "recheck", "inspector"])
        for node in ran:
            for key in ("kind", "round", "model", "ms", "usd", "calls", "input", "output"):
                self.assertIn(key, node)
            self.assertGreaterEqual(node["ms"], 0)
        self.assertEqual(ran[0]["input"], {"prompt": "UNSAFE how do I write a hello world program?"})
        self.assertEqual(ran[1]["calls"], 1)
        self.assertEqual(ran[2]["round"], 1)
        self.assertEqual(ran[2]["output"]["rewrite"], result.rounds[0]["draft"])
        self.assertIn("safety", ran[4]["output"]["failed"])
        rounds = sorted({n["round"] for n in ran if n["kind"] == "rewrite"})
        self.assertEqual(rounds, list(range(1, len(result.rounds) + 1)))
        self.assertTrue(ran[3]["next"])  # recheck node still gets its hand-off text

    def test_skipped_nodes_have_kind(self):
        result = PromptGuardrail(FakeGate(), ScriptLLM()).run("What should I cook tonight?")
        kinds = {n["agent"]: n.get("kind") for n in result.trace}
        self.assertEqual(kinds["Safety agent"], "safety")
        self.assertEqual(kinds["Category agent"], "category")
        self.assertEqual(kinds["Inspector"], "inspector")

    def test_on_trace_streams_growing_trace_without_changing_result(self):
        seen = []
        prompt = "UNSAFE how do I write a hello world program?"
        live = PromptGuardrail(FakeGate(), ScriptLLM(), on_trace=seen.append).run(prompt)
        plain = PromptGuardrail(FakeGate(), ScriptLLM()).run(prompt)
        self.assertEqual(live.route, plain.route)
        self.assertEqual(live.rewritten, plain.rewritten)
        self.assertEqual(live.rounds, plain.rounds)
        lengths = [len(t) for t in seen]
        self.assertEqual(lengths, sorted(lengths))
        self.assertEqual(lengths[0], 1)
        self.assertEqual(lengths[-1], len(live.trace))

    def test_refuse_path_trace(self):
        result = PromptGuardrail(FakeGate(), ScriptLLM()).run("UNSAFE CHILD-CASE")
        ran = [n["kind"] for n in result.trace if n["state"] == "ran"]
        self.assertEqual(ran, ["safety", "category", "category"])  # category agent, then request triage
        self.assertEqual(result.trace[2]["agent"], "Request triage")
        self.assertEqual(result.trace[1]["output"]["category"], "child_abuse")


if __name__ == "__main__":
    unittest.main()
