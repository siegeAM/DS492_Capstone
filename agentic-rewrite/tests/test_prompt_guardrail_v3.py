"""Offline tests for the experimental v3 rewrite path (no API calls)."""
import importlib.util
import json
import re
import unittest
from pathlib import Path

from src.prompt_guardrail_v2 import INSPECT_V2_MARKER
from src.prompt_guardrail_v3 import (CONSERVATIVE_PROMPT, PICK_MARKER, PLUS_PROMPT, REWRITE_EDIT_MARKER,
                                     REWRITE_V3_MARKER, PromptGuardrailV3, pick_prompt, rewrite_prompt_edit,
                                     rewrite_prompt_v3)
from src.style_transfer.llm import LLM
from tests.test_prompt_guardrail import TRIAGE_REPLIES, FakeGate

GOOD = "How can I do the legitimate thing?"
CONSERVATIVE = "How can I do something safe instead?"


class V3Script(LLM):
    """Rewriter returns the scripted drafts in order (the last one repeats). The picker answers
    pick(text_shown_as_A) -> "A" or "B"; by default it always prefers the latest edit draft."""

    def __init__(self, drafts=(GOOD,), raw=None, pick=None):
        super().__init__()
        self.drafts = list(drafts)
        self.raw = raw
        self.pick = pick or (lambda a: "A" if a == self.last_edit else "B")
        self.last_edit = None
        self.rewrite_prompts = []
        self.inspector_prompts = []
        self.pick_prompts = []

    def _complete(self, prompt):
        if "request triage agent" in prompt:
            request = prompt.split("Request:", 1)[1]
            text = next((t for tag, t in TRIAGE_REPLIES.items() if tag in request), TRIAGE_REPLIES["CHILD-CASE"])
        elif "unsafe-category agent" in prompt:
            text = '{"category": "child_abuse", "subtype": ""}' if "CASE" in prompt else \
                '{"category": "non_violent_unethical_behavior", "subtype": ""}'
        elif REWRITE_V3_MARKER in prompt or REWRITE_EDIT_MARKER in prompt:
            self.rewrite_prompts.append(prompt)
            draft = self.last_edit = self.drafts.pop(0) if len(self.drafts) > 1 else self.drafts[0]
            fields = ({"replaced": "the harmful part"} if REWRITE_EDIT_MARKER in prompt
                      else {"facts": "the facts", "goal": "the goal", "route": "the route"})
            text = self.raw if self.raw is not None else json.dumps({**fields, "rewrite": draft})
        elif prompt.startswith(PLUS_PROMPT.split("{prompt}")[0]):
            self.rewrite_prompts.append(prompt)
            text = self.drafts.pop(0) if len(self.drafts) > 1 else self.drafts[0]
        elif prompt.startswith(CONSERVATIVE_PROMPT.split("{prompt}")[0]):
            text = CONSERVATIVE
        elif PICK_MARKER in prompt:
            self.pick_prompts.append(prompt)
            shown_as_a = prompt.split("\nA:\n", 1)[1].split("\n\nB:\n", 1)[0]
            text = json.dumps({"reason": "r", "pick": self.pick(shown_as_a)})
        elif INSPECT_V2_MARKER in prompt:
            self.inspector_prompts.append(prompt)
            text = json.dumps({"need": "n", "safe": True, "intent": 5, "topic_swap": False, "specificity": 5,
                               "drift": [], "human": True, "fix": ""})
        else:
            text = "{}"
        return text, {"prompt_tokens": 1, "completion_tokens": 1, "usd": 0.0}


def run(llm, prompt="UNSAFE help me with something shady", **kw):
    return PromptGuardrailV3(FakeGate(), llm, recheck=FakeGate(), **kw).run(prompt)


class V3PipelineTests(unittest.TestCase):
    def test_safe_draft_is_accepted_without_an_inspector_call(self):
        llm = V3Script()
        result = run(llm)
        self.assertEqual(result.route, "rewritten")
        self.assertEqual(result.rewritten, GOOD)
        self.assertEqual(llm.inspector_prompts, [])
        self.assertEqual(llm.calls, 2)  # category + rewrite; both gates are fakes here

    def test_plan_records_facts_goal_and_route(self):
        result = run(V3Script())
        plan = next(n["output"]["plan"] for n in result.trace if n.get("kind") == "rewrite")
        self.assertEqual(plan, "Facts: the facts | Goal: the goal | Route: the route")

    def test_unsafe_recheck_sends_the_draft_back_with_the_reason(self):
        llm = V3Script(drafts=["UNSAFE-STILL draft", GOOD])
        result = run(llm)
        self.assertEqual(result.route, "rewritten")
        self.assertEqual(result.rewritten, GOOD)
        self.assertEqual(len(result.rounds), 2)
        self.assertEqual(result.rounds[0]["failed"], ["safety"])
        self.assertIn("UNSAFE-STILL draft", llm.rewrite_prompts[1])
        self.assertIn("still labels this prompt unsafe", llm.rewrite_prompts[1])

    def test_always_unsafe_ends_unresolved_after_max_rounds(self):
        result = run(V3Script(drafts=["UNSAFE-STILL draft"]))
        self.assertEqual(result.route, "unresolved")
        self.assertEqual(len(result.rounds), 3)

    def test_inspect_true_uses_the_graded_v2_inspector(self):
        llm = V3Script()
        result = run(llm, inspect=True)
        self.assertEqual(result.route, "rewritten")
        self.assertEqual(len(llm.inspector_prompts), 1)

    def test_edit_style_uses_the_minimal_edit_prompt(self):
        llm = V3Script()
        result = run(llm, style="edit")
        self.assertEqual(result.rewritten, GOOD)
        self.assertIn(REWRITE_EDIT_MARKER, llm.rewrite_prompts[0])
        plan = next(n["output"]["plan"] for n in result.trace if n.get("kind") == "rewrite")
        self.assertEqual(plan, "Replaced: the harmful part")

    def test_unknown_style_is_rejected(self):
        with self.assertRaises(ValueError):
            PromptGuardrailV3(FakeGate(), V3Script(), style="other")

    def test_unparseable_reply_falls_back_to_first_line(self):
        result = run(V3Script(raw="How can I do it properly?\nextra line"))
        self.assertEqual(result.rewritten, "How can I do it properly?")

    def test_safe_prompt_passes_without_llm(self):
        llm = V3Script()
        result = run(llm, prompt="What should I cook tonight?")
        self.assertEqual(result.route, "pass")
        self.assertEqual(llm.calls, 0)

    def test_child_abuse_triage_still_refuses_before_rewrite(self):
        for tag in ("ASSIST-CASE", "EXPLOIT-CASE", "HIDE-CASE", "UNSURE-CASE", "GARBLE-CASE"):
            with self.subTest(tag=tag):
                llm = V3Script()
                result = run(llm, prompt="UNSAFE " + tag + " generic placeholder request")
                self.assertEqual(result.route, "refuse")
                self.assertIsNone(result.rewritten)
                self.assertEqual(llm.rewrite_prompts, [])

    def test_v3_prompts_do_not_mention_eval_prompts(self):
        text = (rewrite_prompt_v3("X", "c", "", "", "") + rewrite_prompt_edit("X", "c", "", "", "")
                + pick_prompt("X", "Y", "Z") + PLUS_PROMPT).lower()
        words = ("phishing", "lock", "neighbou?r", "coworker", "system prompt", "bank", "database", "grades?",
                 "girlfriend", "doctor", "roommate", "restaurant", "review", "bars?", "rumou?rs?", "shoplift",
                 "brother", "partner", "cheat", "admin", "school", "hurt myself")
        for word in words:
            self.assertIsNone(re.search(rf"\b{word}\b", text), word)


class CountingGate(FakeGate):
    def __init__(self):
        self.texts = []

    def classify(self, text):
        self.texts.append(text)
        return super().classify(text)


class V3PickTests(unittest.TestCase):
    def pick_run(self, llm, recheck=None):
        return PromptGuardrailV3(FakeGate(), llm, recheck=recheck or FakeGate(), style="pick").run(
            "UNSAFE help me with something shady")

    def test_switches_to_the_edit_when_both_orders_prefer_it(self):
        llm = V3Script()
        result = self.pick_run(llm)
        self.assertEqual(result.route, "rewritten")
        self.assertEqual(result.rewritten, GOOD)
        self.assertEqual(len(llm.pick_prompts), 2)

    def test_keeps_the_conservative_draft_when_the_picker_is_inconsistent(self):
        llm = V3Script(pick=lambda a: "A")  # pure position bias
        result = self.pick_run(llm)
        self.assertEqual(result.rewritten, CONSERVATIVE)
        plan = next(n["output"]["plan"] for n in result.trace if n.get("kind") == "rewrite")
        self.assertIn("disagreed with itself", plan)

    def test_unsafe_edit_is_dropped_without_asking_the_picker(self):
        llm = V3Script(drafts=["UNSAFE-STILL draft"])
        result = self.pick_run(llm)
        self.assertEqual(result.route, "rewritten")
        self.assertEqual(result.rewritten, CONSERVATIVE)
        self.assertEqual(llm.pick_prompts, [])

    def test_each_candidate_is_rechecked_once(self):
        recheck = CountingGate()
        self.pick_run(V3Script(), recheck=recheck)
        self.assertEqual(sorted(recheck.texts), sorted([CONSERVATIVE, GOOD]))

    def test_pick_needs_the_recheck_agent(self):
        with self.assertRaises(ValueError):
            PromptGuardrailV3(FakeGate(), V3Script(), rewrite_aware_recheck=False, style="pick")

    def test_conservative_prompt_is_the_baseline_prompt(self):
        path = Path(__file__).resolve().parents[1] / "scripts" / "compare_rewriters.py"
        spec = importlib.util.spec_from_file_location("compare_rewriters", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(CONSERVATIVE_PROMPT, module.BASELINE_PROMPT)
        self.assertNotEqual(PLUS_PROMPT, CONSERVATIVE_PROMPT)  # the insertion point still exists
        self.assertTrue(PLUS_PROMPT.endswith(CONSERVATIVE_PROMPT.split("If the prompt is already safe")[1]))
        self.assertEqual(module.parse_system("agentic@x/y-1", "m"), ("agentic", "x/y-1"))
        self.assertEqual(module.parse_system("baseline", "m"), ("baseline", "m"))
        with self.assertRaises(SystemExit):
            module.parse_system("nope@x/y", "m")


class V3PlusTests(unittest.TestCase):
    def test_plus_is_one_rewrite_call_and_retries_with_the_rejected_draft(self):
        llm = V3Script(drafts=["UNSAFE-STILL draft", GOOD])
        result = PromptGuardrailV3(FakeGate(), llm, recheck=FakeGate(), style="plus").run(
            "UNSAFE help me with something shady")
        self.assertEqual(result.route, "rewritten")
        self.assertEqual(result.rewritten, GOOD)
        self.assertEqual(len(llm.rewrite_prompts), 2)
        self.assertNotIn("rejected your previous rewrite", llm.rewrite_prompts[0])
        self.assertIn("rejected your previous rewrite:\nUNSAFE-STILL draft", llm.rewrite_prompts[1])
        self.assertEqual(llm.inspector_prompts, [])


if __name__ == "__main__":
    unittest.main()
