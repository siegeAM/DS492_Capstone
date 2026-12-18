"""LLM backends. OpenRouter is the live backend. StubLLM is for offline tests."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from src.style_transfer.trace_event import trace_event

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "openai/gpt-4o-mini"
# Dollars per token, used only when the API response omits a cost.
_FALLBACK_PRICE = {
    "openai/gpt-4o-mini": (0.15 / 1_000_000, 0.60 / 1_000_000),
    "google/gemini-2.5-flash-lite": (0.10 / 1_000_000, 0.40 / 1_000_000),
    "qwen/qwen3.7-flash": (0.03 / 1_000_000, 0.13 / 1_000_000),
    "google/gemma-3-4b-it": (0.05 / 1_000_000, 0.10 / 1_000_000),
    "mistralai/ministral-3b-2512": (0.10 / 1_000_000, 0.10 / 1_000_000),
    "meta-llama/llama-3.1-8b-instruct": (0.05 / 1_000_000, 0.08 / 1_000_000),
    "meta-llama/llama-3.3-70b-instruct": (0.22 / 1_000_000, 0.50 / 1_000_000),
    "qwen/qwen3-32b": (0.08 / 1_000_000, 0.28 / 1_000_000),
}


def load_project_env() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _field(prompt: str, label: str) -> str:
    match = re.search(rf"^{re.escape(label)}:\s*(.+)$", prompt, flags=re.MULTILINE)
    return match.group(1).strip() if match else ""


def _drop_protected(text: str) -> str:
    text = re.sub(r"n't\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(not|never|until)\b", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


class LLM:
    def __init__(self) -> None:
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.usd = 0.0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        text, usage = self._complete(prompt)
        self.prompt_tokens += int(usage.get("prompt_tokens", 0))
        self.completion_tokens += int(usage.get("completion_tokens", 0))
        self.usd += float(usage.get("usd", 0.0))
        return text

    def _complete(self, prompt: str) -> tuple[str, dict]:
        raise NotImplementedError


class StubLLM(LLM):
    """Drops negations on purpose. The checker path is what puts them back.

    The paper-style judge always answers NO CONFLICT, so a weak self-check
    accepts the loss. This is a control-flow stand-in, not a quality model.
    """

    def __init__(self) -> None:
        super().__init__()
        self.planner_calls = 0

    def _complete(self, prompt: str) -> tuple[str, dict]:
        if "Failed checks:" in prompt:
            style = _field(prompt, "Target style") or "requested"
            original = _field(prompt, "Original sentence")
            text = f"In {style} style: {original}"
        elif "Does the current output conflict" in prompt:
            text = "NO CONFLICT"
        elif prompt.startswith("You are an expert in"):
            style = _field(prompt, "Target style") or "plain"
            original = _field(prompt, "Original sentence")
            text = f"{_drop_protected(original)} ({style})"
        elif "create an abstract plan" in prompt:
            self.planner_calls += 1
            from src.style_transfer.planning import FALLBACK_RAW

            text = FALLBACK_RAW
        else:
            text = "NO CONFLICT"
        words = len(prompt.split()) + len(text.split())
        return text, {"prompt_tokens": words, "completion_tokens": len(text.split()), "usd": 0.0}


class BudgetExceeded(RuntimeError):
    pass


class BoundModel:
    """One OpenRouter client, fixed to a single model id for each call."""

    def __init__(self, inner, model: str) -> None:
        self.inner = inner
        self.model = model

    @property
    def calls(self) -> int:
        return self.inner.calls

    @property
    def usd(self) -> float:
        return self.inner.usd

    def complete(self, prompt: str) -> str:
        self.inner.use(self.model)
        return self.inner.complete(prompt)


class OpenRouterLLM(LLM):
    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 500,
        max_calls: int = 40,
        max_usd: float = 1.0,
        timeout: float = 60,
    ) -> None:
        super().__init__()
        load_project_env()
        self.model = model or os.environ.get("OPENROUTER_MODEL", DEFAULT_MODEL)
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_calls = max_calls
        self.max_usd = max_usd
        self.timeout = timeout
        self.prices = _FALLBACK_PRICE.get(self.model, (1.0 / 1_000_000, 3.0 / 1_000_000))
        if not self.api_key:
            raise RuntimeError(
                "OPENROUTER_API_KEY is not set. Add it to .env in the project "
                "root (that file is gitignored), then rerun."
            )

    def use(self, model: str) -> None:
        self.model = model
        self.prices = _FALLBACK_PRICE.get(model, (1.0 / 1_000_000, 3.0 / 1_000_000))

    def complete(self, prompt: str) -> str:
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"stopped at {self.max_calls} OpenRouter calls")
        if self.usd >= self.max_usd:
            raise BudgetExceeded(f"stopped at ${self.usd:.4f} of the ${self.max_usd:.2f} cap")
        return super().complete(prompt)

    def _complete(self, prompt: str) -> tuple[str, dict]:
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": [
                {
                    "role": "system",
                    "content": "Follow the requested output format exactly. Do not add a preamble.",
                },
                {"role": "user", "content": prompt},
            ],
        }
        request = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "http://localhost",
                "X-Title": "capstone-style-transfer",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            trace_event(
                "A" if exc.code in {401, 403} else "B",
                "llm.py:http_error",
                "openrouter http error",
                {"status": exc.code, "detail": detail},
            )
            raise RuntimeError(f"OpenRouter HTTP {exc.code}: {detail}") from None
        message = (payload.get("choices") or [{}])[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") if isinstance(part, dict) else str(part)
                for part in content
            )
        usage = payload.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        cost = usage.get("cost", usage.get("total_cost"))
        if cost is not None:
            usd = float(cost)
        else:
            usd = prompt_tokens * self.prices[0] + completion_tokens * self.prices[1]
        trace_event(
            "C",
            "llm.py:response",
            "openrouter response",
            {
                "model": self.model,
                "content_chars": len(content or ""),
                "content_is_none": content is None,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "usd": usd,
            },
        )
        if not content or not str(content).strip():
            raise RuntimeError(f"OpenRouter returned no text: {json.dumps(payload)[:300]}")
        return str(content).strip(), {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "usd": usd,
        }
