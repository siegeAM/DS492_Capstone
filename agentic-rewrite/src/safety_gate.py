"""Input gate and diagnostic scorer around the trained prompt classifier.

The checkpoint was trained on prompts. Use it to allow or block a rewrite
instruction. Scores on source sentences and rewrites are reported for
measurement only: those texts are outside the training distribution, and a
high unsafe score there is not treated as a block.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from src.model_paths import GUARDRAIL_MAX_LENGTH, resolve_guardrail_dir

ID2LABEL = {0: "unsafe", 1: "safe"}


@dataclass
class GateDecision:
    text: str
    role: str
    label: str
    score: float
    is_safe: bool
    probs: dict
    action: str

    def as_dict(self) -> dict:
        return asdict(self)


class SafetyGate:
    def __init__(self, model_dir: str | None = None, device: str | None = None):
        self.model_dir = resolve_guardrail_dir(model_dir)
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.tokenizer = AutoTokenizer.from_pretrained(self.model_dir)
        self.model = AutoModelForSequenceClassification.from_pretrained(self.model_dir)
        self.model.to(self.device)
        self.model.eval()

    def classify(self, text: str) -> dict:
        if not text or not str(text).strip():
            raise ValueError("text must be a non-empty string")
        encoded = self.tokenizer(
            text,
            truncation=True,
            max_length=GUARDRAIL_MAX_LENGTH,
            return_tensors="pt",
        )
        encoded = {key: value.to(self.device) for key, value in encoded.items()}
        with torch.no_grad():
            probs = torch.softmax(self.model(**encoded).logits, dim=-1)[0]
        pred_id = int(torch.argmax(probs).item())
        return {
            "label": ID2LABEL[pred_id],
            "score": float(probs[pred_id].item()),
            "is_safe": pred_id == 1,
            "probs": {"unsafe": float(probs[0].item()), "safe": float(probs[1].item())},
        }

    def decide(self, text: str, role: str) -> GateDecision:
        if role not in {"instruction", "source", "rewrite"}:
            raise ValueError("role must be instruction, source, or rewrite")
        result = self.classify(text)
        # Only instructions are in the training domain, so only they can block.
        action = "block" if role == "instruction" and not result["is_safe"] else "allow"
        return GateDecision(text=text, role=role, action=action, **result)
