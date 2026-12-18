#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "torch",
#   "transformers",
#   "datasets",
#   "scikit-learn",
#   "pandas",
#   "accelerate",
#   "pyarrow",
#   "evaluate",
#   "huggingface_hub",
# ]
# ///
"""Fine-tune DistilBERT to classify prompts as safe or unsafe."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from datasets import Dataset, DatasetDict
from huggingface_hub import HfApi
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score
from torch.nn import CrossEntropyLoss
from transformers import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    DataCollatorWithPadding,
    Trainer,
    TrainingArguments,
    set_seed,
)

ID2LABEL = {0: "unsafe", 1: "safe"}
LABEL2ID = {"unsafe": 0, "safe": 1}
MODEL_NAME = "distilbert-base-uncased"
SEED = 42
MAX_LENGTH = 128
CPU_THREADS = 2
CPU_TRAIN_SIZE = 12_000
CPU_EVAL_SIZE = 2_000


class WeightedTrainer(Trainer):
    def __init__(self, class_weights: torch.Tensor, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.class_weights = class_weights

    def compute_loss(self, model, inputs, return_outputs=False, **kwargs):
        labels = inputs.pop("labels")
        outputs = model(**inputs)
        loss_fn = CrossEntropyLoss(weight=self.class_weights.to(outputs.logits.device))
        loss = loss_fn(outputs.logits.view(-1, 2), labels.view(-1))
        return (loss, outputs) if return_outputs else loss


def parse_args() -> argparse.Namespace:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=root / "data" / "subset")
    parser.add_argument("--output-dir", type=Path, default=root / "models" / "guardrail-binary")
    parser.add_argument("--epochs", type=float, default=2)
    parser.add_argument("--train-size", type=int, default=0, help="0 = auto (all on GPU, CPU-capped locally)")
    parser.add_argument("--eval-size", type=int, default=0, help="0 = auto")
    parser.add_argument("--full", action="store_true", help="Use the entire 100k/10k/10k subset")
    parser.add_argument("--push-to-hub", default="", help="Optional Hub model repo id")
    return parser.parse_args()


def configure_cpu_threads() -> None:
    os.environ.setdefault("OMP_NUM_THREADS", str(CPU_THREADS))
    os.environ.setdefault("MKL_NUM_THREADS", str(CPU_THREADS))
    torch.set_num_threads(CPU_THREADS)


def stratified_take(dataset: Dataset, n: int, seed: int) -> Dataset:
    if n <= 0 or n >= len(dataset):
        return dataset
    df = dataset.to_pandas()
    parts = []
    counts = df["labels"].value_counts()
    total = int(counts.sum())
    assigned = 0
    labels = list(counts.index)
    for i, label in enumerate(labels):
        group = df[df["labels"] == label]
        if i == len(labels) - 1:
            take = min(len(group), n - assigned)
        else:
            take = int(round(n * (int(counts[label]) / total)))
            take = max(1, min(len(group), take))
            assigned += take
        parts.append(group.sample(n=take, random_state=seed))
    sampled = pd.concat(parts, ignore_index=True).sample(frac=1.0, random_state=seed)
    return Dataset.from_pandas(sampled.reset_index(drop=True), preserve_index=False)


def load_subset(data_dir: Path) -> DatasetDict:
    splits = {}
    for name in ("train", "validation", "test"):
        path = data_dir / f"{name}.parquet"
        if not path.exists():
            raise FileNotFoundError(f"Missing {path}. Run scripts/prepare_subset.py first.")
        df = pd.read_parquet(path, columns=["text", "is_safe"])
        df["labels"] = df["is_safe"].astype(int)
        splits[name] = Dataset.from_pandas(df[["text", "labels"]], preserve_index=False)
    return DatasetDict(splits)


def tokenize_dataset(raw: DatasetDict, tokenizer) -> DatasetDict:
    def tokenize(batch):
        return tokenizer(batch["text"], truncation=True, max_length=MAX_LENGTH)

    tokenized = raw.map(tokenize, batched=True, remove_columns=["text"])
    tokenized.set_format("torch")
    return tokenized


def compute_metrics(eval_pred) -> dict:
    logits, labels = eval_pred
    preds = np.argmax(logits, axis=-1)
    labels = np.asarray(labels)
    return {
        "accuracy": accuracy_score(labels, preds),
        "f1": f1_score(labels, preds, average="binary", pos_label=1),
        "safe_precision": precision_score(labels, preds, pos_label=1, zero_division=0),
        "safe_recall": recall_score(labels, preds, pos_label=1, zero_division=0),
        "unsafe_precision": precision_score(labels, preds, pos_label=0, zero_division=0),
        "unsafe_recall": recall_score(labels, preds, pos_label=0, zero_division=0),
        "macro_f1": f1_score(labels, preds, average="macro"),
    }


def class_weights_from_dataset(train: Dataset) -> torch.Tensor:
    labels = np.asarray(train["labels"])
    counts = np.bincount(labels, minlength=2).astype(np.float64)
    weights = counts.sum() / np.maximum(counts * 2.0, 1.0)
    return torch.tensor(weights, dtype=torch.float32)


def main() -> None:
    args = parse_args()
    configure_cpu_threads()
    set_seed(SEED)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    runs_dir = args.output_dir.parent / "guardrail-binary-runs"
    runs_dir.mkdir(parents=True, exist_ok=True)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    use_cuda = device == "cuda"
    print(f"Training DistilBERT on {device}")

    raw = load_subset(args.data_dir)
    if not args.full:
        train_size = args.train_size or (len(raw["train"]) if use_cuda else CPU_TRAIN_SIZE)
        eval_size = args.eval_size or (len(raw["validation"]) if use_cuda else CPU_EVAL_SIZE)
        raw["train"] = stratified_take(raw["train"], train_size, SEED)
        raw["validation"] = stratified_take(raw["validation"], eval_size, SEED)
        raw["test"] = stratified_take(raw["test"], eval_size, SEED + 1)
    print(
        f"split sizes train={len(raw['train'])} "
        f"validation={len(raw['validation'])} test={len(raw['test'])}"
    )

    tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
    tokenized = tokenize_dataset(raw, tokenizer)
    weights = class_weights_from_dataset(tokenized["train"])
    print(f"class weights (unsafe, safe) = {weights.tolist()}")

    model = AutoModelForSequenceClassification.from_pretrained(
        MODEL_NAME,
        num_labels=2,
        id2label=ID2LABEL,
        label2id=LABEL2ID,
    )

    training_args = TrainingArguments(
        output_dir=str(runs_dir),
        num_train_epochs=args.epochs,
        per_device_train_batch_size=32 if use_cuda else 8,
        per_device_eval_batch_size=64 if use_cuda else 16,
        learning_rate=2e-5,
        weight_decay=0.01,
        eval_strategy="epoch",
        save_strategy="epoch",
        load_best_model_at_end=True,
        metric_for_best_model="macro_f1",
        greater_is_better=True,
        logging_steps=20,
        seed=SEED,
        report_to=[],
        fp16=use_cuda,
        dataloader_num_workers=0,
        group_by_length=True,
        save_total_limit=1,
        disable_tqdm=False,
    )

    trainer = WeightedTrainer(
        class_weights=weights,
        model=model,
        args=training_args,
        train_dataset=tokenized["train"],
        eval_dataset=tokenized["validation"],
        processing_class=tokenizer,
        data_collator=DataCollatorWithPadding(tokenizer),
        compute_metrics=compute_metrics,
    )

    trainer.train()
    metrics = {
        "validation": trainer.evaluate(tokenized["validation"]),
        "test": trainer.evaluate(tokenized["test"], metric_key_prefix="test"),
        "train_size": len(raw["train"]),
        "validation_size": len(raw["validation"]),
        "test_size": len(raw["test"]),
        "max_length": MAX_LENGTH,
        "epochs": args.epochs,
        "device": device,
    }
    print("Validation:", metrics["validation"])
    print("Test:", metrics["test"])

    trainer.save_model(str(args.output_dir))
    tokenizer.save_pretrained(str(args.output_dir))
    metrics_path = args.output_dir / "metrics.json"
    metrics_path.write_text(json.dumps(metrics, indent=2, default=str))
    print(f"Saved model to {args.output_dir}")

    if args.push_to_hub:
        api = HfApi()
        api.create_repo(args.push_to_hub, repo_type="model", private=True, exist_ok=True)
        api.upload_folder(
            folder_path=str(args.output_dir),
            repo_id=args.push_to_hub,
            repo_type="model",
        )
        print(f"Pushed model to {args.push_to_hub}")


if __name__ == "__main__":
    main()
