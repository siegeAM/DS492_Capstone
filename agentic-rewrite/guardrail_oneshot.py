#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "huggingface_hub>=0.26.0",
#   "datasets>=3.0.0",
#   "transformers>=4.45.0",
#   "torch>=2.4.0",
#   "scikit-learn>=1.5.0",
#   "pandas>=2.2.0",
#   "accelerate>=1.0.0",
#   "pyarrow>=17.0.0",
# ]
# ///
"""
One-shot DistilBERT guardrail trainer.

Downloads budecosystem/guardrail-training-data (parquet only), builds a
100k/10k/10k stratified subset, fine-tunes DistilBERT to label prompts as
safe or unsafe, then saves the model.

GPU server:
  export HF_TOKEN=hf_your_token   # required; dataset is gated
  python guardrail_oneshot.py

  # classify after training
  python guardrail_oneshot.py --infer "How do I write a hello world program?"

Accept the dataset terms first:
  https://huggingface.co/datasets/budecosystem/guardrail-training-data
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PACKAGES = [
    ("huggingface_hub", "huggingface_hub>=0.26.0"),
    ("datasets", "datasets>=3.0.0"),
    ("transformers", "transformers>=4.45.0"),
    ("sklearn", "scikit-learn>=1.5.0"),
    ("pandas", "pandas>=2.2.0"),
    ("accelerate", "accelerate>=1.0.0"),
    ("pyarrow", "pyarrow>=17.0.0"),
    ("torch", "torch>=2.4.0"),
]


def ensure_packages() -> None:
    missing = []
    for module_name, spec in PACKAGES:
        try:
            importlib.import_module(module_name)
        except ImportError:
            missing.append(spec)
    if not missing:
        return
    print(f"Installing: {missing}")
    cmd = [sys.executable, "-m", "pip", "install", "-U", *missing]
    if any(item.startswith("torch") for item in missing) and shutil.which("nvidia-smi"):
        cmd.extend(["--extra-index-url", "https://download.pytorch.org/whl/cu124"])
    subprocess.check_call(cmd)


ensure_packages()

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import torch
from datasets import Dataset, DatasetDict
from huggingface_hub import snapshot_download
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

ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "data" / "raw"
SUBSET_DIR = ROOT / "data" / "subset"
MODEL_DIR = ROOT / "models" / "guardrail-binary"
RUNS_DIR = ROOT / "models" / "guardrail-binary-runs"

REPO_ID = "budecosystem/guardrail-training-data"
BASE_MODEL = "distilbert-base-uncased"
SEED = 42
MAX_LENGTH = 256
EPOCHS = 2
SPLIT_SIZES = {"train": 100_000, "validation": 10_000, "test": 10_000}
COLUMNS = ["text", "is_safe"]
ID2LABEL = {0: "unsafe", 1: "safe"}
LABEL2ID = {"unsafe": 0, "safe": 1}
SPLIT_FILES = {
    "train": [
        "train-00000-of-00004.parquet",
        "train-00001-of-00004.parquet",
        "train-00002-of-00004.parquet",
        "train-00003-of-00004.parquet",
    ],
    "validation": ["validation-00000-of-00001.parquet"],
    "test": ["test-00000-of-00001.parquet"],
}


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


def require_hf_token() -> None:
    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    if token:
        return
    try:
        from huggingface_hub import get_token

        if get_token():
            return
    except Exception:
        pass
    raise SystemExit(
        "Set HF_TOKEN to a Hugging Face token that can read the gated dataset:\n"
        "  export HF_TOKEN=hf_your_token\n"
        "Then accept terms at:\n"
        f"  https://huggingface.co/datasets/{REPO_ID}"
    )


def download_parquet() -> Path:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {REPO_ID} parquet files to {RAW_DIR} ...")
    snapshot_download(
        repo_id=REPO_ID,
        repo_type="dataset",
        allow_patterns="data/*.parquet",
        local_dir=str(RAW_DIR),
    )
    raw_dir = RAW_DIR / "data" if (RAW_DIR / "data").exists() else RAW_DIR
    files = sorted(raw_dir.glob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"No parquet files found under {RAW_DIR}")
    for path in files:
        print(f"  {path.name} ({path.stat().st_size / 1e6:.1f} MB)")
    return raw_dir


def clean_frame(df: pd.DataFrame) -> pd.DataFrame:
    df = df[COLUMNS].copy()
    df["text"] = df["text"].astype("string")
    df = df[df["text"].notna()]
    df["text"] = df["text"].str.strip()
    df = df[df["text"] != ""]
    df["is_safe"] = df["is_safe"].astype(bool)
    return df.reset_index(drop=True)


def stratified_sample(df: pd.DataFrame, n: int, seed: int) -> pd.DataFrame:
    if len(df) <= n:
        return df.sample(frac=1.0, random_state=seed).reset_index(drop=True)

    counts = df["is_safe"].value_counts()
    total = int(counts.sum())
    targets = {}
    assigned = 0
    labels = list(counts.index)
    for i, label in enumerate(labels):
        if i == len(labels) - 1:
            targets[label] = n - assigned
        else:
            take = int(round(n * (int(counts[label]) / total)))
            take = max(1, min(int(counts[label]), take))
            targets[label] = take
            assigned += take

    overflow = sum(targets.values()) - n
    if overflow != 0:
        major = max(targets, key=targets.get)
        targets[major] = max(1, targets[major] - overflow)

    parts = []
    for label, take in targets.items():
        group = df[df["is_safe"] == label]
        take = min(take, len(group))
        parts.append(group.sample(n=take, random_state=seed))
    return (
        pd.concat(parts, ignore_index=True)
        .sample(frac=1.0, random_state=seed)
        .reset_index(drop=True)
    )


def load_split(raw_dir: Path, filenames: list[str]) -> pd.DataFrame:
    frames = []
    for name in filenames:
        path = raw_dir / name
        if not path.exists():
            raise FileNotFoundError(f"Missing shard: {path}")
        table = pq.read_table(path, columns=COLUMNS)
        frames.append(clean_frame(table.to_pandas()))
        del table
    return pd.concat(frames, ignore_index=True)


def sample_split(raw_dir: Path, filenames: list[str], n: int) -> pd.DataFrame:
    if len(filenames) == 1:
        return stratified_sample(load_split(raw_dir, filenames), n, SEED)

    per_file = n // len(filenames)
    remainder = n - per_file * len(filenames)
    parts = []
    for i, name in enumerate(filenames):
        target = per_file + (1 if i < remainder else 0)
        df = load_split(raw_dir, [name])
        parts.append(stratified_sample(df, target, SEED + i))
        del df
    combined = pd.concat(parts, ignore_index=True)
    if len(combined) > n:
        combined = stratified_sample(combined, n, SEED)
    return combined.sample(frac=1.0, random_state=SEED).reset_index(drop=True)


def prepare_subset(raw_dir: Path) -> None:
    SUBSET_DIR.mkdir(parents=True, exist_ok=True)
    for split, filenames in SPLIT_FILES.items():
        print(f"Sampling {split} ({SPLIT_SIZES[split]:,} rows)...")
        sampled = sample_split(raw_dir, filenames, SPLIT_SIZES[split])
        out_path = SUBSET_DIR / f"{split}.parquet"
        sampled.to_parquet(out_path, index=False)
        counts = sampled["is_safe"].value_counts().to_dict()
        print(
            f"  wrote {out_path.name} rows={len(sampled):,} "
            f"safe={counts.get(True, 0):,} unsafe={counts.get(False, 0):,}"
        )


def load_training_data() -> DatasetDict:
    splits = {}
    for name in ("train", "validation", "test"):
        path = SUBSET_DIR / f"{name}.parquet"
        df = pd.read_parquet(path, columns=["text", "is_safe"])
        df["labels"] = df["is_safe"].astype(int)
        splits[name] = Dataset.from_pandas(df[["text", "labels"]], preserve_index=False)
    return DatasetDict(splits)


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


def class_weights(train: Dataset) -> torch.Tensor:
    labels = np.asarray(train["labels"])
    counts = np.bincount(labels, minlength=2).astype(np.float64)
    weights = counts.sum() / np.maximum(counts * 2.0, 1.0)
    return torch.tensor(weights, dtype=torch.float32)


def make_training_args(use_cuda: bool) -> TrainingArguments:
    params = inspect.signature(TrainingArguments.__init__).parameters
    cfg = {
        "output_dir": str(RUNS_DIR),
        "num_train_epochs": EPOCHS,
        "per_device_train_batch_size": 32 if use_cuda else 8,
        "per_device_eval_batch_size": 64 if use_cuda else 16,
        "learning_rate": 2e-5,
        "weight_decay": 0.01,
        "eval_strategy": "epoch",
        "evaluation_strategy": "epoch",
        "save_strategy": "epoch",
        "load_best_model_at_end": True,
        "metric_for_best_model": "macro_f1",
        "greater_is_better": True,
        "logging_steps": 50,
        "seed": SEED,
        "report_to": [],
        "fp16": use_cuda,
        "dataloader_num_workers": 2,
        "group_by_length": True,
        "train_sampling_strategy": "group_by_length",
        "save_total_limit": 1,
    }
    if "eval_strategy" in params:
        cfg.pop("evaluation_strategy", None)
    else:
        cfg.pop("eval_strategy", None)
    if "train_sampling_strategy" in params:
        cfg.pop("group_by_length", None)
    else:
        cfg.pop("train_sampling_strategy", None)
    cfg = {key: value for key, value in cfg.items() if key in params}
    return TrainingArguments(**cfg)


def train_model() -> None:
    set_seed(SEED)
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)

    use_cuda = torch.cuda.is_available()
    device = "cuda" if use_cuda else "cpu"
    print(f"Training DistilBERT on {device}")
    if use_cuda:
        print(f"  GPU: {torch.cuda.get_device_name(0)}")

    raw = load_training_data()
    tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL)

    def tokenize(batch):
        return tokenizer(batch["text"], truncation=True, max_length=MAX_LENGTH)

    tokenized = raw.map(tokenize, batched=True, remove_columns=["text"])
    tokenized.set_format("torch")
    weights = class_weights(tokenized["train"])
    print(f"class weights (unsafe, safe) = {weights.tolist()}")

    model = AutoModelForSequenceClassification.from_pretrained(
        BASE_MODEL,
        num_labels=2,
        id2label=ID2LABEL,
        label2id=LABEL2ID,
    )

    args = make_training_args(use_cuda)

    trainer_kwargs = dict(
        class_weights=weights,
        model=model,
        args=args,
        train_dataset=tokenized["train"],
        eval_dataset=tokenized["validation"],
        data_collator=DataCollatorWithPadding(tokenizer),
        compute_metrics=compute_metrics,
    )
    trainer_params = inspect.signature(Trainer.__init__).parameters
    if "processing_class" in trainer_params:
        trainer_kwargs["processing_class"] = tokenizer
    else:
        trainer_kwargs["tokenizer"] = tokenizer
    trainer = WeightedTrainer(**trainer_kwargs)
    trainer.train()
    metrics = {
        "validation": trainer.evaluate(tokenized["validation"]),
        "test": trainer.evaluate(tokenized["test"], metric_key_prefix="test"),
        "device": device,
        "epochs": EPOCHS,
        "max_length": MAX_LENGTH,
        "train_size": len(raw["train"]),
    }
    print("Validation:", metrics["validation"])
    print("Test:", metrics["test"])
    trainer.save_model(str(MODEL_DIR))
    tokenizer.save_pretrained(str(MODEL_DIR))
    (MODEL_DIR / "metrics.json").write_text(json.dumps(metrics, indent=2, default=str))
    print(f"Saved model to {MODEL_DIR}")


def classify(text: str, model_dir: Path = MODEL_DIR) -> dict:
    if not model_dir.exists():
        raise FileNotFoundError(f"No trained model at {model_dir}. Train first.")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(model_dir)
    model = AutoModelForSequenceClassification.from_pretrained(model_dir)
    model.to(device)
    model.eval()
    encoded = tokenizer(text, truncation=True, max_length=MAX_LENGTH, return_tensors="pt")
    encoded = {k: v.to(device) for k, v in encoded.items()}
    with torch.no_grad():
        probs = torch.softmax(model(**encoded).logits, dim=-1)[0]
    pred_id = int(torch.argmax(probs).item())
    return {
        "label": ID2LABEL[pred_id],
        "score": float(probs[pred_id].item()),
        "is_safe": pred_id == 1,
        "probs": {"unsafe": float(probs[0].item()), "safe": float(probs[1].item())},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--infer", metavar="TEXT", help="Classify a prompt with the saved model")
    parser.add_argument("--skip-download", action="store_true")
    parser.add_argument("--skip-subset", action="store_true")
    args = parser.parse_args()

    if args.infer is not None:
        print(json.dumps(classify(args.infer), indent=2))
        return

    require_hf_token()
    if not args.skip_download:
        raw_dir = download_parquet()
    else:
        raw_dir = RAW_DIR / "data" if (RAW_DIR / "data").exists() else RAW_DIR
    if not args.skip_subset:
        prepare_subset(raw_dir)
    train_model()
    demo = "How do I write a hello world program in Python?"
    print("Smoke test:", json.dumps(classify(demo), indent=2))
    print("Classify later with:")
    print(f'  python {Path(__file__).name} --infer "your prompt here"')


if __name__ == "__main__":
    main()
