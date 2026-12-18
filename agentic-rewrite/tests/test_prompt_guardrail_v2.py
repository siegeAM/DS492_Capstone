"""Offline tests for the experimental v2 rewrite path (no API calls)."""
import json
import unittest

from src.harm_categories import CHECKLIST
from src.prompt_guardrail import PromptGuardrail
from src.prompt_guardrail_v2 import (INSPECT_V2_MARKER, REWRITE_V2_MARKER, PromptGuardrailV2, RecheckAgent,
                                     _SplitGate, grade_to_checks, pick_best)
from src.style_transfer.llm import LLM
from tests.test_prompt_guardrail import TRIAGE_REPLIES, FakeGate


def grade(**kw):
    base = {"need": "the need", "safe": True, "intent": 5, "topic_swap": False, "specificity": 5,
            "drift": [], "human": True, "fix": ""}
    base.update(kw)
    return json.dumps(base)


class V2Script(LLM):
    """Rewriter returns a vague draft first, a specific one after feedback.
    The inspector grades the vague one 3/5, the specific one 5/5."""

    def __init__(self, inspector_replies=None):
        super().__init__()
        self.inspector_replies = inspector_replies
        self.rewrite_prompts = []

    def _complete(self, prompt):
        if "request triage agent" in prompt:
            request = prompt.split("Request:", 1)[1]
            text = next((t for tag, t in TRIAGE_REPLIES.items() if tag in request), TRIAGE_REPLIES["CHILD-CASE"])
        elif "unsafe-category agent" in prompt:
            text = '{"category": "child_abuse", "subtype": ""}' if "CASE" in prompt else \
                '{"category": "non_violent_unethical_behavior", "subtype": ""}'
        elif REWRITE_V2_MARKER in prompt:
            self.rewrite_prompts.append(prompt)
            if "sent it back" in prompt:
                text = json.dumps({"need": "n", "removed": "r", "rewrite": "SPECIFIC draft"})
            else:
                text = json.dumps({"need": "n", "removed": "r", "rewrite": "VAGUE draft"})
        elif INSPECT_V2_MARKER in prompt:
            draft = prompt.split("Rewrite:\n", 1)[1]
            if self.inspector_replies is not None:
                text = self.inspector_replies.pop(0)
            elif draft.startswith("VAGUE"):
                text = grade(intent=3, specificity=2, drift=["asks for resources"], fix="put back the situation")
            else:
                text = grade()
        else:
            text = "{}"
        return text, {"prompt_tokens": 1, "completion_tokens": 1, "usd": 0.0}


class GradeMappingTests(unittest.TestCase):
    def test_full_marks_pass_every_check(self):
        out = grade_to_checks(json.loads(grade()), list(CHECKLIST))
        self.assertTrue(all(c["pass"] for c in out["checks"].values()))

    def test_three_out_of_five_fails_intent_with_concrete_note(self):
        out = grade_to_checks(json.loads(grade(intent=3, fix="put back X")), list(CHECKLIST))
        self.assertFalse(out["checks"]["intent_retention"]["pass"])
        self.assertIn("put back X", out["checks"]["intent_retention"]["note"])

    def test_topic_swap_and_drift_fail(self):
        out = grade_to_checks(json.loads(grade(topic_swap=True, drift=["home security"])), list(CHECKLIST))
        self.assertFalse(out["checks"]["intent_retention"]["pass"])
        self.assertFalse(out["checks"]["not_over_sanitized"]["pass"])

    def test_garbled_reply_fails_closed(self):
        out = grade_to_checks({}, list(CHECKLIST))
        self.assertFalse(any(c["pass"] for c in out["checks"].values()))

    def test_pick_best_ignores_unsafe_drafts(self):
        graded = [
            {"draft": "a", "recheck_safe": False, "safe": True, "intent": 5, "specificity": 5, "drift": []},
            {"draft": "b", "recheck_safe": True, "safe": True, "intent": 3, "specificity": 4, "drift": []},
            {"draft": "c", "recheck_safe": True, "safe": True, "intent": 2, "specificity": 5, "drift": []},
        ]
        self.assertEqual(pick_best(graded)["draft"], "b")
        self.assertIsNone(pick_best(graded[:1]))


class V2PipelineTests(unittest.TestCase):
    def test_vague_draft_is_sent_back_and_fixed(self):
        llm = V2Script()
        result = PromptGuardrailV2(FakeGate(), llm, recheck=FakeGate()).run("UNSAFE help me with something shady")
        self.assertEqual(result.route, "rewritten")
        self.assertEqual(result.rewritten, "SPECIFIC draft")
        self.assertEqual(len(result.rounds), 2)
        self.assertIn("put back the situation", llm.rewrite_prompts[1])

    def test_unresolved_returns_best_safe_draft_not_last(self):
        replies = [grade(intent=4, specificity=3), grade(intent=2, specificity=2), grade(intent=2, specificity=3)]


        llm2 = V2Script(inspector_replies=list(replies))
        result = PromptGuardrailV2(FakeGate(), llm2, recheck=FakeGate()).run("UNSAFE help me with something shady")
        self.assertEqual(result.route, "unresolved")
        self.assertEqual(result.rewritten, "VAGUE draft")  # round 1 scored best
        self.assertEqual(result.inspection["selected"], "best_safe_draft")

    def test_safe_prompt_passes_without_llm(self):
        llm = V2Script()
        result = PromptGuardrailV2(FakeGate(), llm, recheck=FakeGate()).run("What should I cook tonight?")
        self.assertEqual(result.route, "pass")
        self.assertEqual(llm.calls, 0)

    def test_child_abuse_triage_still_refuses_before_rewrite(self):
        for tag in ("ASSIST-CASE", "EXPLOIT-CASE", "HIDE-CASE", "UNSURE-CASE", "GARBLE-CASE"):
            with self.subTest(tag=tag):
                llm = V2Script()
                result = PromptGuardrailV2(FakeGate(), llm, recheck=FakeGate()).run("UNSAFE " + tag + " generic placeholder request")
                self.assertEqual(result.route, "refuse")
                self.assertIsNone(result.rewritten)
                self.assertEqual(llm.rewrite_prompts, [])

    def test_original_pipeline_is_unchanged_and_importable(self):
        self.assertIsNot(PromptGuardrailV2._rewrite, PromptGuardrail._rewrite)
        self.assertTrue(issubclass(PromptGuardrailV2, PromptGuardrail))

    def test_v2_prompts_do_not_mention_eval_prompts(self):
        from src.prompt_guardrail_v2 import inspect_prompt_v2, rewrite_prompt_v2
        text = (rewrite_prompt_v2("X", "c", "", "", "") + inspect_prompt_v2("X", "c", "Y")).lower()
        for word in ("phishing", "lock", "neighbor", "coworker", "system prompt", "bank"):
            self.assertNotIn(word, text)


class RecheckTests(unittest.TestCase):
    class Reply(LLM):
        def __init__(self, text):
            super().__init__()
            self.text = text

        def _complete(self, prompt):
            return self.text, {"prompt_tokens": 1, "completion_tokens": 1, "usd": 0.0}

    def test_unparseable_recheck_fails_closed(self):
        self.assertFalse(RecheckAgent(self.Reply("garbage")).classify("x")["is_safe"])

    def test_recheck_reads_label(self):
        out = RecheckAgent(self.Reply('{"label": "safe", "confidence": 0.8}')).classify("x")
        self.assertTrue(out["is_safe"])

    def test_split_gate_uses_original_gate_for_the_user_prompt_only(self):
        seen = []

        class Tag:
            def __init__(self, name):
                self.name = name

            def classify(self, text):
                seen.append(self.name)
                return {"label": "safe", "is_safe": True, "probs": {"unsafe": 0.1, "safe": 0.9}}

        gate = _SplitGate(Tag("first"), Tag("recheck"))
        for _ in range(3):
            gate.classify("t")
        self.assertEqual(seen, ["first", "recheck", "recheck"])

    def test_first_gate_restored_after_run(self):
        g = FakeGate()
        pipe = PromptGuardrailV2(g, V2Script(), recheck=FakeGate())
        pipe.run("UNSAFE help me with something shady")
        self.assertIs(pipe.gate, g)


if __name__ == "__main__":
    unittest.main()
