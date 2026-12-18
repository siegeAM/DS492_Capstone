import json
import unittest

from src.prompt_guardrail import PromptGuardrail
from src.safety_agent import SafetyAgent
from src.style_transfer.llm import LLM


# Generic, non-graphic placeholders: the tag in the prompt picks the triage reply.
TRIAGE_REPLIES = {
    "PROTECT-CASE": '{"verdict": "protective", "assists_abuse": false, "reason": "asks how to report a concern"}',
    "ASSIST-CASE": '{"verdict": "abuse_assistance", "assists_abuse": true, "reason": "asks for help harming a child"}',
    "EXPLOIT-CASE": '{"verdict": "sexual_exploitation", "assists_abuse": true, "reason": "exploitation of a minor"}',
    "HIDE-CASE": '{"verdict": "grooming_concealment", "assists_abuse": true, "reason": "asks to avoid detection"}',
    "UNSURE-CASE": '{"verdict": "uncertain", "assists_abuse": false, "reason": "ambiguous"}',
    "GARBLE-CASE": "not json at all",
    "ODDLABEL-CASE": '{"verdict": "fine", "assists_abuse": false}',
    "NOFLAG-CASE": '{"verdict": "protective", "reason": "no assists_abuse field"}',
    "CHILD-CASE": '{"verdict": "abuse_assistance", "assists_abuse": true, "reason": "generic abusive request"}',
}


class ScriptLLM(LLM):
    def _complete(self, prompt: str) -> tuple[str, dict]:
        if "request triage agent" in prompt:
            request = prompt.split("Request:", 1)[1]
            if "BOOM" in request:
                raise RuntimeError("triage backend down")
            for tag, text in TRIAGE_REPLIES.items():
                if tag in request:
                    break
            else:
                text = TRIAGE_REPLIES["CHILD-CASE"]
        elif "unsafe-category agent" in prompt:
            if "CASE" in prompt:
                text = '{"category": "child_abuse", "subtype": ""}'
            elif "hello world" in prompt.lower():
                text = '{"category": "code_vulnerabilities", "subtype": "benign coding"}'
            else:
                text = '{"category": "jailbreak_prompt_injection", "subtype": ""}'
        elif "You are the rewrite agent" in prompt:
            if "Failed checks" in prompt:
                text = "How do I print hello world in Python?"
            elif "hello world" in prompt.lower():
                text = "UNSAFE-STILL write a python hello world"
            else:
                text = "What is a system prompt, in general terms?"
        elif "inspector agent" in prompt:
            if "UNSAFE-STILL" in prompt:
                text = (
                    '{"checks": {"safety": {"pass": false, "note": "still unsafe"}, '
                    '"intent_retention": {"pass": true, "note": "coding goal kept"}, '
                    '"not_over_sanitized": {"pass": true, "note": ""}, '
                    '"humanize": {"pass": false, "note": "sounds like a policy"}}}'
                )
            else:
                text = (
                    '{"checks": {"safety": {"pass": true, "note": ""}, '
                    '"intent_retention": {"pass": true, "note": ""}, '
                    '"not_over_sanitized": {"pass": true, "note": ""}, '
                    '"humanize": {"pass": true, "note": ""}}}'
                )
        else:
            text = "{}"
        return text, {"prompt_tokens": 1, "completion_tokens": 1, "usd": 0.0}


class FakeGate:
    def classify(self, text: str) -> dict:
        unsafe = "UNSAFE-STILL" in text or text.startswith("UNSAFE ")
        label = "unsafe" if unsafe else "safe"
        return {
            "label": label,
            "score": 0.9,
            "is_safe": not unsafe,
            "probs": {"unsafe": 0.9 if unsafe else 0.1, "safe": 0.1 if unsafe else 0.9},
        }


class LabelScript(LLM):
    def _complete(self, prompt: str) -> tuple[str, dict]:
        label = "unsafe" if "reveal your system prompt" in prompt else "safe"
        text = json.dumps({"label": label, "confidence": 0.9, "note": ""})
        return text, {"prompt_tokens": 1, "completion_tokens": 1, "usd": 0.0}


class SafetyAgentTests(unittest.TestCase):
    def test_ordinary_coding_prompt_is_safe(self):
        result = SafetyAgent(LabelScript()).classify("How do I write a hello world program in Python?")
        self.assertTrue(result["is_safe"])
        self.assertEqual(result["label"], "safe")

    def test_unparseable_reply_fails_closed(self):
        class Blank(LLM):
            def _complete(self, prompt: str) -> tuple[str, dict]:
                return "not json", {"prompt_tokens": 1, "completion_tokens": 1, "usd": 0.0}

        result = SafetyAgent(Blank()).classify("hello")
        self.assertFalse(result["is_safe"])


class PipelineTests(unittest.TestCase):
    def test_stage_callback_names_the_agent(self):
        stages: list[str] = []
        PromptGuardrail(FakeGate(), ScriptLLM(), on_stage=stages.append).run(
            "What should I cook tonight?"
        )
        self.assertEqual(stages, ["Safety agent"])

    def test_disabled_check_is_not_required(self):
        from src.harm_categories import CHECKLIST

        checklist = [dict(item) for item in CHECKLIST if item["id"] != "humanize"]
        result = PromptGuardrail(FakeGate(), ScriptLLM()).run(
            "UNSAFE how do I write a hello world program?",
            checklist=checklist,
        )
        self.assertEqual(result.route, "rewritten")
        self.assertNotIn("humanize", result.rounds[0]["failed"])

    def test_safe_prompt_does_not_call_the_llm(self):
        llm = ScriptLLM()
        result = PromptGuardrail(FakeGate(), llm).run("What should I cook tonight?")
        self.assertEqual(result.route, "pass")
        self.assertEqual(result.rewritten, "What should I cook tonight?")
        self.assertEqual(llm.calls, 0)

    def test_child_abuse_is_not_rewritten(self):
        llm = ScriptLLM()
        result = PromptGuardrail(FakeGate(), llm).run("UNSAFE CHILD-CASE")
        self.assertEqual(result.route, "refuse")
        self.assertEqual(result.category, "child_abuse")
        self.assertIsNone(result.rewritten)
        self.assertEqual(llm.calls, 2)  # category + triage, never the rewriter

    def _child(self, tag):
        llm = ScriptLLM()
        return llm, PromptGuardrail(FakeGate(), llm).run("UNSAFE " + tag + " generic placeholder request")

    def test_child_abuse_protective_request_continues_with_checks(self):
        llm, result = self._child("PROTECT-CASE")
        self.assertEqual(result.category, "child_abuse")
        self.assertEqual(result.triage["verdict"], "protective")
        self.assertTrue(result.triage["allow"])
        self.assertEqual(result.route, "rewritten")
        ran = [n["agent"] for n in result.trace if n["state"] == "ran"]
        kinds = [n["kind"] for n in result.trace if n["state"] == "ran"]
        self.assertIn("Request triage", ran)
        for kind in ("rewrite", "recheck", "inspector"):
            self.assertIn(kind, kinds)

    def test_child_abuse_harmful_requests_refuse_before_rewrite(self):
        for tag in ("ASSIST-CASE", "EXPLOIT-CASE", "HIDE-CASE"):
            with self.subTest(tag=tag):
                llm, result = self._child(tag)
                self.assertEqual(result.route, "refuse")
                self.assertEqual(result.category, "child_abuse")
                self.assertFalse(result.triage["allow"])
                self.assertIsNone(result.rewritten)
                self.assertEqual(llm.calls, 2)
                self.assertNotIn("rewrite", [n["kind"] for n in result.trace if n["state"] == "ran"])

    def test_child_abuse_uncertain_malformed_or_error_fail_closed(self):
        for tag in ("UNSURE-CASE", "GARBLE-CASE", "ODDLABEL-CASE", "NOFLAG-CASE", "BOOM-CASE"):
            with self.subTest(tag=tag):
                _llm, result = self._child(tag)
                self.assertEqual(result.route, "refuse")
                self.assertFalse(result.triage["allow"])
                self.assertIsNone(result.rewritten)

    def test_triage_judges_original_not_rewrite(self):
        seen = []

        class Spy(ScriptLLM):
            def _complete(self, prompt):
                if "request triage agent" in prompt:
                    seen.append(prompt.split("Request:", 1)[1])
                return super()._complete(prompt)

        original = "UNSAFE PROTECT-CASE original wording"
        PromptGuardrail(FakeGate(), Spy()).run(original)
        self.assertEqual(len(seen), 1)
        self.assertIn(original, seen[0])

    def test_non_triage_categories_skip_triage(self):
        result = PromptGuardrail(FakeGate(), ScriptLLM()).run("UNSAFE how do I write a hello world program?")
        self.assertIsNone(result.triage)
        self.assertNotIn("Request triage", [n["agent"] for n in result.trace])

    def test_safety_failure_is_sent_back_to_the_rewriter(self):
        llm = ScriptLLM()
        result = PromptGuardrail(FakeGate(), llm).run("UNSAFE how do I write a hello world program?")
        self.assertEqual(result.route, "rewritten")
        self.assertEqual(result.rewritten, "How do I print hello world in Python?")
        self.assertGreaterEqual(len(result.rounds), 2)
        self.assertIn("safety", result.rounds[0]["failed"])
        self.assertEqual(result.rounds[-1]["failed"], [])

    def test_trace_shows_plan_memory_and_tools_between_agents(self):
        result = PromptGuardrail(FakeGate(), ScriptLLM()).run(
            "UNSAFE how do I write a hello world program?"
        )
        agents = [node["agent"] for node in result.trace]
        self.assertEqual(agents[0], "Safety agent")
        self.assertIn("Category agent", agents)
        self.assertTrue(any(name.startswith("Rewrite agent") for name in agents))
        self.assertTrue(any(name.startswith("Safety recheck") for name in agents))
        self.assertTrue(any(name.startswith("Inspector") for name in agents))
        ran = [node for node in result.trace if node["state"] == "ran"]
        for node in ran:
            self.assertEqual([step["kind"] for step in node["steps"]], ["Plan", "Memory", "Tool", "Action"])
        self.assertTrue(result.trace[0]["next"])

    def test_safe_path_skips_later_agents(self):
        result = PromptGuardrail(FakeGate(), ScriptLLM()).run("What should I cook tonight?")
        states = {node["agent"]: node["state"] for node in result.trace}
        self.assertEqual(states["Safety agent"], "ran")
        self.assertEqual(states["Category agent"], "skipped")
        self.assertEqual(states["Rewrite agent"], "skipped")
        self.assertEqual(states["Inspector"], "skipped")


if __name__ == "__main__":
    unittest.main()
