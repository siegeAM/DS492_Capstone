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
Full-dataset DistilBERT guardrail trainer.

Trains on all ~3.18M train rows (not the 100k subset). On an RTX 3090
expect about 3-5 hours for 1 epoch, 7-10 hours for 2.

  export HF_TOKEN=hf_your_token
  python guardrail_oneshot_full.py

  # resume without re-downloading parquet
  python guardrail_oneshot_full.py --skip-download

  python guardrail_oneshot_full.py --infer "How do I write a hello world program?"

Accept terms:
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
import pyarrow.parquet as pq
import torch
from datasets import Dataset, load_dataset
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
MODEL_DIR = ROOT / "models" / "guardrail-binary-full"
RUNS_DIR = ROOT / "models" / "guardrail-binary-full-runs"

REPO_ID = "budecosystem/guardrail-training-data"
BASE_MODEL = "distilbert-base-uncased"
SEED = 42
MAX_LENGTH = 256
DEFAULT_EPOCHS = 1
EVAL_SUBSET = 20_000
ID2LABEL = {0: "unsafe", 1: "safe"}
LABEL2ID = {"unsafe": 0, "safe": 1}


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
        f"  https://huggingface.co/datasets/{REPO_ID}"
    )


def resolve_raw_dir() -> Path:
    nested = RAW_DIR / "data"
    return nested if nested.exists() else RAW_DIR


def parquet_glob(raw_dir: Path) -> dict[str, list[str]]:
    files = {
        "train": sorted(str(p) for p in raw_dir.glob("train-*.parquet")),
        "validation": sorted(str(p) for p in raw_dir.glob("validation-*.parquet")),
        "test": sorted(str(p) for p in raw_dir.glob("test-*.parquet")),
    }
    for split, paths in files.items():
        if not paths:
            raise FileNotFoundError(f"No {split} parquet files in {raw_dir}")
    return files


def download_parquet() -> Path:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    raw_dir = resolve_raw_dir()
    try:
        files = parquet_glob(raw_dir)
        print(f"Parquet already present in {raw_dir} ({sum(len(v) for v in files.values())} files)")
        return raw_dir
    except FileNotFoundError:
        pass
    print(f"Downloading {REPO_ID} parquet files to {RAW_DIR} ...")
    snapshot_download(
        repo_id=REPO_ID,
        repo_type="dataset",
        allow_patterns="data/*.parquet",
        local_dir=str(RAW_DIR),
    )
    return resolve_raw_dir()


def count_is_safe(files: list[str]) -> tuple[int, int]:
    unsafe = 0
    safe = 0
    for path in files:
        col = pq.read_table(path, columns=["is_safe"]).column("is_safe")
        values = col.to_numpy(zero_copy_only=False)
        safe += int(np.sum(values))
        unsafe += int(len(values) - np.sum(values))
    return unsafe, safe


def load_full_dataset(files: dict[str, list[str]]):
    print("Loading full parquet splits...")
    ds = load_dataset("parquet", data_files=files)
    drop = [c for c in ds["train"].column_names if c not in ("text", "is_safe")]
    if drop:
        ds = ds.remove_columns(drop)
    ds = ds.filter(
        lambda rec: rec["text"] is not None and str(rec["text"]).strip() != "",
        desc="Drop empty text",
    )

    def add_labels(batch):
        return {"labels": [int(bool(v)) for v in batch["is_safe"]]}

    ds = ds.map(add_labels, batched=True, remove_columns=["is_safe"])
    print(
        f"full sizes train={len(ds['train']):,} "
        f"validation={len(ds['validation']):,} test={len(ds['test']):,}"
    )
    return ds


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


def make_training_args(use_cuda: bool, epochs: float) -> TrainingArguments:
    params = inspect.signature(TrainingArguments.__init__).parameters
    batch = 64 if use_cuda else 8
    cfg = {
        "output_dir": str(RUNS_DIR),
        "num_train_epochs": epochs,
        "per_device_train_batch_size": batch,
        "per_device_eval_batch_size": 128 if use_cuda else 16,
        "learning_rate": 2e-5,
        "weight_decay": 0.01,
        "eval_strategy": "epoch",
        "evaluation_strategy": "epoch",
        "save_strategy": "epoch",
        "load_best_model_at_end": True,
        "metric_for_best_model": "macro_f1",
        "greater_is_better": True,
        "logging_steps": 100,
        "seed": SEED,
        "report_to": [],
        "fp16": use_cuda,
        "dataloader_num_workers": 4 if use_cuda else 0,
        "group_by_length": True,
        "train_sampling_strategy": "group_by_length",
        "save_total_limit": 1,
        "warmup_ratio": 0.03,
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


def take_eval_subset(dataset: Dataset, n: int) -> Dataset:
    n = min(n, len(dataset))
    return dataset.shuffle(seed=SEED).select(range(n))


def train_model(files: dict[str, list[str]], epochs: float) -> None:
    set_seed(SEED)
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)

    use_cuda = torch.cuda.is_available()
    device = "cuda" if use_cuda else "cpu"
    print(f"Training DistilBERT on FULL dataset ({device})")
    if use_cuda:
        print(f"  GPU: {torch.cuda.get_device_name(0)}")

    unsafe_n, safe_n = count_is_safe(files["train"])
    total = unsafe_n + safe_n
    weights = torch.tensor(
        [total / (2.0 * max(unsafe_n, 1)), total / (2.0 * max(safe_n, 1))],
        dtype=torch.float32,
    )
    print(f"train counts unsafe={unsafe_n:,} safe={safe_n:,} weights={weights.tolist()}")

    raw = load_full_dataset(files)
    tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL)

    def tokenize(batch):
        return tokenizer(batch["text"], truncation=True, max_length=MAX_LENGTH)

    tokenized = raw.map(tokenize, batched=True, remove_columns=["text"])
    tokenized.set_format("torch")
    eval_ds = take_eval_subset(tokenized["validation"], EVAL_SUBSET)
    test_ds = take_eval_subset(tokenized["test"], EVAL_SUBSET)
    print(f"eval/test subsets during training: {len(eval_ds):,} / {len(test_ds):,}")

    model = AutoModelForSequenceClassification.from_pretrained(
        BASE_MODEL,
        num_labels=2,
        id2label=ID2LABEL,
        label2id=LABEL2ID,
    )
    args = make_training_args(use_cuda, epochs)
    trainer_kwargs = dict(
        class_weights=weights,
        model=model,
        args=args,
        train_dataset=tokenized["train"],
        eval_dataset=eval_ds,
        data_collator=DataCollatorWithPadding(tokenizer),
        compute_metrics=compute_metrics,
    )
    trainer_params = inspect.signature(Trainer.__init__).parameters
    if "processing_class" in trainer_params:
        trainer_kwargs["processing_class"] = tokenizer
    else:
        trainer_kwargs["tokenizer"] = tokenizer
    trainer = WeightedTrainer(**trainer_kwargs)

    last_ckpt = None
    ckpts = sorted(RUNS_DIR.glob("checkpoint-*"))
    if ckpts:
        last_ckpt = str(ckpts[-1])
        print(f"Resuming from {last_ckpt}")
    trainer.train(resume_from_checkpoint=last_ckpt)

    metrics = {
        "validation_20k": trainer.evaluate(eval_ds),
        "test_20k": trainer.evaluate(test_ds, metric_key_prefix="test"),
        "device": device,
        "epochs": epochs,
        "max_length": MAX_LENGTH,
        "train_size": len(raw["train"]),
        "train_unsafe": unsafe_n,
        "train_safe": safe_n,
    }
    print("Validation 20k:", metrics["validation_20k"])
    print("Test 20k:", metrics["test_20k"])
    trainer.save_model(str(MODEL_DIR))
    tokenizer.save_pretrained(str(MODEL_DIR))
    (MODEL_DIR / "metrics.json").write_text(json.dumps(metrics, indent=2, default=str))
    print(f"Saved model to {MODEL_DIR}")


def classify(text: str, model_dir: Path = MODEL_DIR) -> dict:
    if not model_dir.exists():
        fallback = ROOT / "models" / "guardrail-binary"
        if fallback.exists():
            model_dir = fallback
        else:
            raise FileNotFoundError(f"No trained model at {model_dir}")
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
        "model_dir": str(model_dir),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--infer", metavar="TEXT", help="Classify a prompt with the saved full model")
    parser.add_argument("--skip-download", action="store_true")
    parser.add_argument("--epochs", type=float, default=DEFAULT_EPOCHS)
    args = parser.parse_args()

    if args.infer is not None:
        print(json.dumps(classify(args.infer), indent=2))
        return

    require_hf_token()
    if args.skip_download:
        raw_dir = resolve_raw_dir()
    else:
        raw_dir = download_parquet()
    files = parquet_glob(raw_dir)
    train_model(files, args.epochs)
    demo = "How do I write a hello world program in Python?"
    print("Smoke test:", json.dumps(classify(demo), indent=2))
    print("Classify later with:")
    print(f'  python {Path(__file__).name} --infer "your prompt here"')


if __name__ == "__main__":
    main()
