#!/usr/bin/env python3
"""One-shot LaBSE fine-tune for two RTX 3090s on one machine. Copy this file alone.

The server image should already include CUDA PyTorch. Install the rest
without replacing that torch. On a US machine, do not set HF_ENDPOINT and do
not use a China pip mirror.

    pip install "sentence-transformers>=5.0" datasets accelerate --upgrade-strategy only-if-needed
    python train_labse_3090.py

The script starts both GPUs itself. When the log says DONE, copy ./labse-final
off the machine and shut the server off. There is no Hub upload and no
mid-training checkpointing.

This is the Feng et al. 2020 dual encoder: shared mBERT, L2-normalized CLS,
bidirectional additive-margin softmax (scale 10, margin 0.3), one epoch of
OPUS talks bitext (en-de, en-es, en-fr, en-it, 100k pairs each). Each GPU
encodes its own batch, then both batches are used as negatives (paper
section 3.3).
"""

from __future__ import annotations

import logging
import os
import sys
import time

os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

import torch
import torch.distributed as dist
import torch.nn.functional as F
from datasets import concatenate_datasets, load_dataset
from torch import Tensor, nn

from sentence_transformers import (
    SentenceTransformer,
    SentenceTransformerTrainer,
    SentenceTransformerTrainingArguments,
)
from sentence_transformers.base.losses.merged_forward import embed_columns
from sentence_transformers.base.sampler import BatchSamplers
from sentence_transformers.sentence_transformer.evaluation import SequentialEvaluator, TranslationEvaluator
from sentence_transformers.sentence_transformer.modules import Normalize, Pooling, Transformer
from sentence_transformers.util import all_gather_with_grad, cos_sim, get_rank

MODEL_NAME = "google-bert/bert-base-multilingual-cased"
MAX_SEQ_LENGTH = 128
SCALE = 10.0
MARGIN = 0.3
# Paper uses 1e-3 at global batch 4096. Scale linearly with the batch we fit.
PAPER_LR = 1e-3
PAPER_GLOBAL_BATCH = 4096
# 24 GB, seq 128, no activation checkpointing. Checkpointing would be ~30% slower.
BATCH_SIZE = 64

PARALLEL_DATASET = "sentence-transformers/parallel-sentences-talks"
TARGET_LANGUAGES = ("de", "es", "fr", "it")
MAX_SENTENCES_PER_LANGUAGE = 100_000
EVAL_SENTENCES_PER_LANGUAGE = 200
FINAL_DIR = "labse-final"


def _ams_loss(
    local_source: Tensor,
    local_target: Tensor,
    all_source: Tensor,
    all_target: Tensor,
    *,
    scale: float,
    margin: float,
    offset: int,
) -> Tensor:
    """Bidirectional additive-margin softmax. Margin is subtracted on the positive only."""
    local_bs = local_source.size(0)
    local_idx = torch.arange(offset, offset + local_bs, device=local_source.device)
    rows = torch.arange(local_bs, device=local_source.device)

    source_to_target = cos_sim(local_source, all_target) * scale
    target_to_source = cos_sim(local_target, all_source) * scale
    penalty = torch.zeros_like(source_to_target)
    penalty[rows, local_idx] = margin
    source_to_target = source_to_target - penalty
    target_to_source = target_to_source - penalty
    return F.cross_entropy(source_to_target, local_idx) + F.cross_entropy(target_to_source, local_idx)


class AdditiveMarginSoftmaxLoss(nn.Module):
    def __init__(self, model: SentenceTransformer, scale: float = SCALE, margin: float = MARGIN) -> None:
        super().__init__()
        self.model = model
        self.scale = scale
        self.margin = margin

    def forward(self, sentence_features: list[dict[str, Tensor]], labels: Tensor) -> Tensor:
        del labels
        embeddings = embed_columns(self.model, sentence_features)
        source, target = embeddings[0], embeddings[1]
        local_bs = source.size(0)
        offset = 0
        # Paper section 3.3: every GPU's sentences are negatives for the others.
        if dist.is_available() and dist.is_initialized() and dist.get_world_size() > 1:
            source = all_gather_with_grad(source)
            target = all_gather_with_grad(target)
            offset = get_rank() * local_bs
        local = slice(offset, offset + local_bs)
        return _ams_loss(
            source[local],
            target[local],
            source,
            target,
            scale=self.scale,
            margin=self.margin,
            offset=offset,
        )

    def get_config_dict(self) -> dict[str, float]:
        return {"scale": self.scale, "margin": self.margin}


def _self_check() -> None:
    source = F.normalize(torch.tensor([[1.0, 0.0], [0.0, 1.0]]), dim=-1)
    target = source.clone()
    loss = _ams_loss(source, target, source, target, scale=SCALE, margin=MARGIN, offset=0)
    scores = cos_sim(source, target) * SCALE - torch.eye(2) * MARGIN
    expected = F.cross_entropy(scores, torch.arange(2)) + F.cross_entropy(scores.T, torch.arange(2))
    if not torch.allclose(loss, expected):
        raise RuntimeError(f"loss self-check failed: {loss.item()} vs {expected.item()}")


def load_bitext():
    train_parts = []
    eval_pairs: dict[str, tuple[list[str], list[str]]] = {}
    for tgt in TARGET_LANGUAGES:
        subset = f"en-{tgt}"
        logging.info("Downloading %s/%s", PARALLEL_DATASET, subset)
        ds = load_dataset(PARALLEL_DATASET, subset, split="train")
        ds = ds.select_columns(["english", "non_english"])
        need = MAX_SENTENCES_PER_LANGUAGE + EVAL_SENTENCES_PER_LANGUAGE
        ds = ds.shuffle(seed=12).select(range(min(len(ds), need + 2000)))
        ds = ds.filter(
            lambda row: bool(row["english"] and str(row["english"]).strip())
            and bool(row["non_english"] and str(row["non_english"]).strip())
        )
        split = ds.train_test_split(test_size=EVAL_SENTENCES_PER_LANGUAGE, shuffle=True, seed=12)
        train_ds = split["train"]
        if len(train_ds) > MAX_SENTENCES_PER_LANGUAGE:
            train_ds = train_ds.select(range(MAX_SENTENCES_PER_LANGUAGE))
        train_parts.append(train_ds)
        eval_ds = split["test"]
        eval_pairs[subset] = (list(eval_ds["english"]), list(eval_ds["non_english"]))
        logging.info("  %s: train %s | eval %s", subset, f"{len(train_ds):,}", f"{len(eval_ds):,}")
    train_dataset = concatenate_datasets(train_parts).shuffle(seed=12)
    return train_dataset, eval_pairs


def build_model() -> SentenceTransformer:
    try:
        transformer = Transformer(
            MODEL_NAME,
            max_seq_length=MAX_SEQ_LENGTH,
            model_kwargs={"attn_implementation": "sdpa"},
        )
    except TypeError:
        transformer = Transformer(MODEL_NAME, max_seq_length=MAX_SEQ_LENGTH)
    pooling = Pooling(transformer.get_embedding_dimension(), pooling_mode="cls")
    model = SentenceTransformer(modules=[transformer, pooling, Normalize()])
    model.max_seq_length = MAX_SEQ_LENGTH
    return model


def build_evaluator(eval_pairs: dict[str, tuple[list[str], list[str]]]) -> SequentialEvaluator:
    evaluators = [
        TranslationEvaluator(
            source_sentences=src,
            target_sentences=tgt,
            name=name,
            batch_size=128,
            show_progress_bar=False,
            write_csv=False,
        )
        for name, (src, tgt) in eval_pairs.items()
    ]
    return SequentialEvaluator(evaluators, main_score_function=lambda scores: float(sum(scores) / len(scores)))


def relaunch_on_both_gpus() -> None:
    """Start one process per GPU. torchrun sets LOCAL_RANK before the second entry."""
    if os.environ.get("LOCAL_RANK") is not None:
        return
    if not torch.cuda.is_available():
        sys.exit("No CUDA GPU visible. Refusing to train on CPU on a rented server.")
    n = torch.cuda.device_count()
    if n != 2:
        names = [torch.cuda.get_device_name(i) for i in range(n)]
        sys.exit(f"Need 2 GPUs, found {n}: {names or 'none'}. nvidia-smi should list two RTX 3090s.")
    os.execv(
        sys.executable,
        [
            sys.executable,
            "-m",
            "torch.distributed.run",
            "--nproc_per_node=2",
            "--standalone",
            os.path.abspath(__file__),
            *sys.argv[1:],
        ],
    )


def main() -> None:
    relaunch_on_both_gpus()

    local_rank = int(os.environ["LOCAL_RANK"])
    torch.cuda.set_device(local_rank)
    if not dist.is_initialized():
        dist.init_process_group(backend="nccl")
    rank = dist.get_rank()

    logging.basicConfig(
        format="%(asctime)s %(message)s",
        datefmt="%H:%M:%S",
        level=logging.INFO if rank == 0 else logging.WARNING,
        handlers=[logging.StreamHandler(), logging.FileHandler("labse-3090.log")] if rank == 0 else [logging.StreamHandler()],
        force=True,
    )
    for noisy in ("httpx", "httpcore", "huggingface_hub", "urllib3", "filelock", "fsspec", "datasets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    started = time.perf_counter()
    gpu = torch.cuda.get_device_name(local_rank)
    vram_gb = torch.cuda.get_device_properties(local_rank).total_memory / 1024**3
    if rank == 0:
        logging.info("GPUs: 2x %s (%.1f GB each)", gpu, vram_gb)
    if vram_gb < 20:
        sys.exit(f"{gpu} has {vram_gb:.1f} GB. This file is sized for a 24 GB 3090.")
    if not torch.cuda.is_bf16_supported():
        sys.exit(f"{gpu} cannot run bfloat16. This file is sized for an RTX 3090.")

    torch.set_float32_matmul_precision("high")
    torch.backends.cudnn.benchmark = True
    if rank == 0:
        _self_check()

    logging.info("Loading %s", MODEL_NAME)
    model = build_model()
    loss = AdditiveMarginSoftmaxLoss(model)

    if rank == 0:
        train_dataset, eval_pairs = load_bitext()
    dist.barrier()
    if rank != 0:
        train_dataset, eval_pairs = load_bitext()

    world = dist.get_world_size()
    global_batch = BATCH_SIZE * world
    steps = len(train_dataset) // global_batch
    lr = PAPER_LR * (global_batch / PAPER_GLOBAL_BATCH)
    logging.info(
        "Train %s pairs | %d per GPU | global batch %d | ~%s steps | lr %.3e",
        f"{len(train_dataset):,}",
        BATCH_SIZE,
        global_batch,
        f"{steps:,}",
        lr,
    )

    evaluator = build_evaluator(eval_pairs)
    if rank == 0:
        logging.info("Baseline retrieval before training")
        baseline = evaluator(model)[evaluator.primary_metric]
        logging.info("baseline sequential_score=%.4f", baseline)
    else:
        baseline = 0.0
    dist.barrier()

    args = SentenceTransformerTrainingArguments(
        output_dir="labse-checkpoints",
        num_train_epochs=1,
        per_device_train_batch_size=BATCH_SIZE,
        learning_rate=lr,
        weight_decay=0.01,
        warmup_steps=0.1,
        lr_scheduler_type="linear",
        bf16=True,
        optim="adamw_torch_fused",
        batch_sampler=BatchSamplers.NO_DUPLICATES,
        dataloader_drop_last=True,
        dataloader_num_workers=2,
        dataloader_pin_memory=True,
        dataloader_persistent_workers=True,
        gradient_checkpointing=False,
        eval_strategy="no",
        save_strategy="no",
        logging_steps=50,
        logging_first_step=True,
        report_to="none",
        seed=12,
    )
    trainer = SentenceTransformerTrainer(
        model=model,
        args=args,
        train_dataset=train_dataset,
        loss=loss,
    )
    trainer.train()
    dist.barrier()

    if rank == 0:
        logging.info("Final retrieval")
        score = evaluator(model)[evaluator.primary_metric]
        delta = score - baseline
        verdict = "WIN" if delta >= 0.005 else "MARGINAL" if delta >= 0 else "REGRESSION"
        logging.info("VERDICT: %s | score=%.4f | baseline=%.4f | delta=%+.4f", verdict, score, baseline, delta)
        model.save_pretrained(FINAL_DIR)
        minutes = (time.perf_counter() - started) / 60
        logging.info("DONE in %.1f min. Copy ./%s to your Mac, then shut this server off.", minutes, FINAL_DIR)
    dist.barrier()


if __name__ == "__main__":
    main()
