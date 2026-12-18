from __future__ import annotations

from pathlib import Path

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

ID2LABEL = {0: "unsafe", 1: "safe"}
LABEL2ID = {"unsafe": 0, "safe": 1}


class GuardrailClassifier:
    def __init__(self, model_dir: str | Path | None = None, device: str | None = None):
        if model_dir is None:
            from src.model_paths import resolve_guardrail_dir

            self.model_dir = resolve_guardrail_dir()
        else:
            self.model_dir = Path(model_dir)
            if not self.model_dir.exists():
                raise FileNotFoundError(
                    f"No trained model at {self.model_dir}. Run scripts/train.py first."
                )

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
            max_length=256,
            return_tensors="pt",
        )
        encoded = {k: v.to(self.device) for k, v in encoded.items()}

        with torch.no_grad():
            logits = self.model(**encoded).logits
            probs = torch.softmax(logits, dim=-1)[0]

        pred_id = int(torch.argmax(probs).item())
        label = ID2LABEL[pred_id]
        score = float(probs[pred_id].item())
        return {
            "label": label,
            "score": score,
            "is_safe": pred_id == 1,
            "probs": {"unsafe": float(probs[0].item()), "safe": float(probs[1].item())},
        }


def classify(text: str, model_dir: str | Path | None = None) -> dict:
    return GuardrailClassifier(model_dir=model_dir).classify(text)
