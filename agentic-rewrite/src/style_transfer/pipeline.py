"""Paper self-check loop, and the same loop with deterministic fact checks."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from src.style_transfer.checks import missing_items
from src.style_transfer.llm import LLM
from src.style_transfer.trace_event import trace_event
from src.style_transfer.metrics import score_pair
from src.style_transfer.planning import Plan, fallback_plan, parse_plan, partners
from src.style_transfer.styles import style_examples


@dataclass
class StepTrace:
    name: str
    output: str
    revisions: int
    failures_after: list[str]


@dataclass
class TransferResult:
    mode: str
    style: str
    source: str
    output: str
    plan_fallback: bool
    plan_steps: list[str]
    llm_calls: int
    revisions: int
    seconds: float
    prompt_tokens: int
    completion_tokens: int
    usd: float
    steps: list[StepTrace] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        payload = {
            "mode": self.mode,
            "style": self.style,
            "source": self.source,
            "output": self.output,
            "plan_fallback": self.plan_fallback,
            "plan_steps": self.plan_steps,
            "llm_calls": self.llm_calls,
            "revisions": self.revisions,
            "seconds": round(self.seconds, 3),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "usd": self.usd,
            "steps": [
                {
                    "name": step.name,
                    "output": step.output,
                    "revisions": step.revisions,
                    "failures_after": step.failures_after,
                }
                for step in self.steps
            ],
            "metrics": self.metrics,
        }
        return payload


class StyleTransfer:
    def __init__(
        self,
        llm: LLM,
        max_checker_rounds: int = 3,
        max_self_check_rounds: int = 5,
    ) -> None:
        self.llm = llm
        self.max_checker_rounds = max_checker_rounds
        self.max_self_check_rounds = max_self_check_rounds
        self._plans: dict[str, Plan] = {}

    def run(self, text: str, style: str, mode: str = "checker", embed=None) -> TransferResult:
        if mode not in {"paper", "checker"}:
            raise ValueError("mode must be 'paper' or 'checker'")
        started = time.perf_counter()
        calls_before = self.llm.calls
        tokens_before = (self.llm.prompt_tokens, self.llm.completion_tokens, self.llm.usd)
        plan = self._plan_for(style)
        previous: list[tuple[str, str]] = []
        traces: list[StepTrace] = []
        revisions = 0
        for step in plan.steps:
            draft = self._one_sentence(
                self.llm.complete(self._agent_prompt(step, text, style, previous, mode))
            )
            step_revisions = 0
            if mode == "checker":
                draft, used = self._repair_with_checks(text, style, draft)
                step_revisions += used
            for interaction in partners(plan, step.name):
                other = interaction.right if _same(interaction.left, step.name) else interaction.left
                matched = [item for item in plan.steps if _same(item.name, other)]
                if not matched:
                    continue
                other_step = matched[0]
                for _ in range(self.max_self_check_rounds):
                    verdict = self.llm.complete(
                        self._judge_prompt(step, other_step, text, draft)
                    )
                    if verdict.upper().startswith("NO CONFLICT"):
                        break
                    draft = self._one_sentence(
                        self.llm.complete(self._conflict_prompt(text, style, draft, verdict))
                    )
                    step_revisions += 1
            if mode == "checker":
                draft, used = self._repair_with_checks(text, style, draft)
                step_revisions += used
            failures = missing_items(text, draft) if mode == "checker" else []
            revisions += step_revisions
            traces.append(
                StepTrace(step.name, draft, step_revisions, failures)
            )
            previous.append((step.name, draft))
        output = previous[-1][1]
        trace_event(
            "E",
            "pipeline.py:run",
            "transfer finished",
            {
                "mode": mode,
                "style": style,
                "missing": missing_items(text, output),
                "revisions": revisions,
                "llm_calls": self.llm.calls - calls_before,
            },
        )
        return TransferResult(
            mode=mode,
            style=style,
            source=text,
            output=output,
            plan_fallback=plan.used_fallback,
            plan_steps=[step.name for step in plan.steps],
            llm_calls=self.llm.calls - calls_before,
            revisions=revisions,
            seconds=time.perf_counter() - started,
            prompt_tokens=self.llm.prompt_tokens - tokens_before[0],
            completion_tokens=self.llm.completion_tokens - tokens_before[1],
            usd=self.llm.usd - tokens_before[2],
            steps=traces,
            metrics=score_pair(text, output, embed=embed),
        )

    def _plan_for(self, style: str) -> Plan:
        key = style.strip().lower()
        cached = self._plans.get(key)
        if cached is not None:
            return cached
        raw = self.llm.complete(self._planner_prompt(key))
        parsed = parse_plan(raw)
        if parsed is None:
            raw = self.llm.complete(
                "Your previous reply did not follow the format. Reply again with "
                "only a Plan of 3 to 5 numbered steps and one Interaction plan "
                "line. Do not rewrite a sentence.\n\n"
                + self._planner_prompt(key)
            )
            parsed = parse_plan(raw)
        plan = parsed if parsed is not None else fallback_plan()
        trace_event(
            "D",
            "pipeline.py:plan",
            "planner parsed",
            {
                "style": key,
                "parsed": parsed is not None,
                "used_fallback": plan.used_fallback,
                "steps": len(plan.steps),
            },
        )
        self._plans[key] = plan
        return plan

    def _repair_with_checks(self, text: str, style: str, draft: str) -> tuple[str, int]:
        used = 0
        while missing_items(text, draft) and used < self.max_checker_rounds:
            draft = self._one_sentence(
                self.llm.complete(
                    self._checker_prompt(text, style, draft, missing_items(text, draft))
                )
            )
            used += 1
        return draft, used

    def _planner_prompt(self, style: str) -> str:
        examples = style_examples(style)
        rendered = "\n".join(f"- {example}" for example in examples) or "- (no examples)"
        return (
            "You will be provided with a style name and a set of example sentences in "
            "that style. Your task is to analyze the examples and create an abstract plan "
            "within 5 steps for transforming a given sentence into the specified style. "
            "The plan should outline key stylistic characteristics, such as tone, vocabulary, "
            "sentence structure, and any specific patterns or rules observed in the examples. "
            "The plan should be a general guideline for style transfer.\n\n"
            f"Style: {style}\n"
            f"Styled Sentence Examples:\n{rendered}\n\n"
            "Write exactly two sections.\n"
            "Plan:\n"
            "1. <Name>: <one sentence>\n"
            "2. <Name>: <one sentence>\n"
            "3. <Name>: <one sentence>\n"
            "Interaction plan: <Agent A> & <Agent B>\n"
        )

    def _agent_prompt(self, step, text: str, style: str, previous, mode: str) -> str:
        prior = "\n".join(f"- {name}: {output}" for name, output in previous) or "- (none)"
        extra = ""
        if mode == "checker":
            from src.style_transfer.checks import must_keep

            items = ", ".join(must_keep(text)) or "(none)"
            extra = f"\nFacts you must not drop: {items}\n"
        return (
            f"You are an expert in {step.name}. Given the original sentence and the "
            f"target style, please transfer the sentence according to {step.description}, "
            "using only the information provided below.\n\n"
            f"Target style: {style}\n"
            f"Original sentence: {text}\n"
            f"Previous agent outputs:\n{prior}\n"
            f"{extra}\n"
            "Return only the rewritten sentence.\n"
        )

    def _judge_prompt(self, step, other, text: str, draft: str) -> str:
        return (
            "You are checking a style transfer step for conflicts.\n"
            f"Subtask just completed: {step.name} — {step.description}\n"
            f"Partner subtask: {other.name} — {other.description}\n"
            f"Original sentence: {text}\n"
            f"Current output: {draft}\n\n"
            "Does the current output conflict with the partner subtask's goal?\n"
            "Reply with exactly one of:\n"
            "CONFLICT: <what is wrong and how to fix it>\n"
            "NO CONFLICT\n"
        )

    def _conflict_prompt(self, text: str, style: str, draft: str, verdict: str) -> str:
        return (
            "Revise the current sentence to resolve the conflict. Keep the target style "
            "and do not add facts.\n\n"
            f"Target style: {style}\n"
            f"Original sentence: {text}\n"
            f"Current sentence: {draft}\n"
            f"Conflict: {verdict}\n\n"
            "Return only the revised sentence.\n"
        )

    def _checker_prompt(self, text: str, style: str, draft: str, failures: list[str]) -> str:
        lines = "\n".join(f"- Missing must-keep item: {item}" for item in failures)
        return (
            "Revise the current sentence so it satisfies every failed check, while staying "
            "in the target style. Do not add facts that were not in the original.\n\n"
            f"Target style: {style}\n"
            f"Original sentence: {text}\n"
            f"Current sentence: {draft}\n"
            f"Failed checks:\n{lines}\n\n"
            "Return only the revised sentence.\n"
        )

    @staticmethod
    def _one_sentence(text: str) -> str:
        stripped = text.strip().strip('"')
        for line in stripped.splitlines():
            line = line.strip()
            if line:
                return line
        return stripped


def _same(left: str, right: str) -> bool:
    from src.style_transfer.planning import normalize_name

    return normalize_name(left) == normalize_name(right)
