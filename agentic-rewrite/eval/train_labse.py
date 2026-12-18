#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "sentence-transformers[train]>=5.0",
#     "datasets>=2.19.0",
#     "accelerate>=0.26.0",
#     "trackio",
# ]
# ///
"""Train a LaBSE-style multilingual sentence embedding (Feng et al., 2020).

Paper: https://arxiv.org/abs/2007.01852

What this follows from the paper
- Dual encoder with one shared transformer (Section 2, Figure 1).
- Sentence vector = l2-normalized [CLS] from the last block (Section 3.2).
- Training-time scale of 10 on the normalized embeddings (Section 3.2, footnote 11).
- Bidirectional translation-ranking loss (Eq. 2) with additive margin softmax,
  margin 0.3 (Eqs. 3-4; the log from Eq. 1 wraps the margin-adjusted fraction).
- In-batch negatives, gathered across devices when training is distributed
  (Section 3.3, cross-accelerator negative sampling).
- Initialization from a pretrained multilingual BERT, which is the paper's
  "Base w/ mBERT vocab + AMS + pre-training" setup (Section 3.2, Table 2).
  mBERT already supplies the MLM pre-training. The released LaBSE checkpoint
  additionally uses a 501,153-wordpiece vocabulary and a custom MLM+TLM
  progressive-stacking pre-training on ~17B sentences; that stage is not
  rerun here.
- AdamW with linear decay. The paper uses learning rate 1e-3 at global batch
  4096 (Section 3.2). The learning rate is scaled linearly with the batch
  that fits on this machine.
- Max sequence length 128 (Section 3.2).
- No mined hard negatives. The paper found they did not help (Appendix B).

Bitext is public OPUS talks data, not the paper's 6B mined CommonCrawl pairs.
The paper notes that with a pretrained encoder, on the order of 200M pairs
is enough and that 50k steps at batch 4096 already saturates. This script
trains one epoch on a per-language cap so a single language cannot dominate
(the paper caps each language at 100M pairs).

    uv run train_labse.py
    SMOKE_TEST=1 uv run train_labse.py
"""

from __future__ import annotations

import argparse
import logging
import os
from contextlib import nullcontext

import torch
import torch.nn.functional as F
from datasets import concatenate_datasets, load_dataset
from torch import Tensor, nn

from sentence_transformers import (
    SentenceTransformer,
    SentenceTransformerModelCardData,
    SentenceTransformerTrainer,
    SentenceTransformerTrainingArguments,
)
from sentence_transformers.base.sampler import BatchSamplers
from sentence_transformers.sentence_transformer.evaluation import SequentialEvaluator, TranslationEvaluator
from sentence_transformers.base.losses.merged_forward import embed_columns
from sentence_transformers.sentence_transformer.modules import Normalize, Pooling, Transformer
from sentence_transformers.util import all_gather_with_grad, cos_sim, get_rank


def autocast_ctx():
    """bf16/fp16 autocast for evaluator calls outside the trainer."""
    if not torch.cuda.is_available():
        return nullcontext()
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    return torch.autocast("cuda", dtype=dtype)


def log_trackio_dashboard():
    """Surface the Trackio dashboard URL so the user can watch training live."""
    try:
        from huggingface_hub import whoami

        hf_user = whoami().get("name")
        if hf_user:
            logging.info(
                f"Trackio dashboard (live training progress): https://huggingface.co/spaces/{hf_user}/trackio"
            )
    except Exception:
        pass


# Public BERT-base multilingual cased: the pretrained encoder in Section 3.2.
MODEL_NAME = "google-bert/bert-base-multilingual-cased"
# Feng et al. 2020, Section 3.2.
MAX_SEQ_LENGTH = 128
SCALE = 10.0
MARGIN = 0.3
PAPER_LR = 1e-3
PAPER_GLOBAL_BATCH = 4096

PARALLEL_DATASET = "sentence-transformers/parallel-sentences-talks"
SOURCE_LANGUAGE = "en"
# High-resource pairs present in the talks corpus. The paper trains 109 languages.
TARGET_LANGUAGES = ("de", "es", "fr", "it")

MAX_SENTENCES_PER_LANGUAGE = 100_000
EVAL_SENTENCES_PER_LANGUAGE = 500
OUTPUT_DIR = "models/labse-mbert-ams"
RUN_NAME = "labse-mbert-ams"
SMOKE_TEST = os.environ.get("SMOKE_TEST") == "1"


def _local_bidirectional_ams_loss(
    local_source: Tensor,
    local_target: Tensor,
    all_source: Tensor,
    all_target: Tensor,
    *,
    scale: float,
    margin: float,
    offset: int,
) -> Tensor:
    """Eqs. 2-4: scale cosine by 10, subtract margin on the positive, sum both directions."""
    local_bs = local_source.size(0)
    local_idx = torch.arange(offset, offset + local_bs, device=local_source.device)
    rows = torch.arange(local_bs, device=local_source.device)

    source_to_target = cos_sim(local_source, all_target) * scale
    target_to_source = cos_sim(local_target, all_source) * scale

    pos_margin = torch.zeros_like(source_to_target)
    pos_margin[rows, local_idx] = margin
    source_to_target = source_to_target - pos_margin
    target_to_source = target_to_source - pos_margin

    loss_s2t = F.cross_entropy(source_to_target, local_idx)
    loss_t2s = F.cross_entropy(target_to_source, local_idx)
    return loss_s2t + loss_t2s


class AdditiveMarginSoftmaxLoss(nn.Module):
    """LaBSE dual-encoder loss: bidirectional additive margin softmax."""

    def __init__(
        self,
        model: SentenceTransformer,
        scale: float = SCALE,
        margin: float = MARGIN,
        gather_across_devices: bool = False,
    ) -> None:
        super().__init__()
        if scale <= 0:
            raise ValueError("scale must be positive (paper uses 10).")
        if margin < 0:
            raise ValueError("margin must be non-negative (paper uses 0.3).")
        self.model = model
        self.scale = scale
        self.margin = margin
        self.gather_across_devices = gather_across_devices

    def forward(self, sentence_features: list[dict[str, Tensor]], labels: Tensor) -> Tensor:
        del labels  # positives are the paired column, not an explicit label
        embeddings = embed_columns(self.model, sentence_features)
        if len(embeddings) < 2:
            raise ValueError(f"AMS loss expects (source, target) columns, got {len(embeddings)}")
        source, target = embeddings[0], embeddings[1]
        local_bs = source.size(0)
        offset = 0
        if self.gather_across_devices:
            source = all_gather_with_grad(source)
            target = all_gather_with_grad(target)
            offset = get_rank() * local_bs
        local_idx = slice(offset, offset + local_bs)
        return _local_bidirectional_ams_loss(
            source[local_idx],
            target[local_idx],
            source,
            target,
            scale=self.scale,
            margin=self.margin,
            offset=offset,
        )

    def get_config_dict(self) -> dict[str, float | bool]:
        return {
            "scale": self.scale,
            "margin": self.margin,
            "gather_across_devices": self.gather_across_devices,
        }

    @property
    def citation(self) -> str:
        return """
@misc{feng2020languageagnosticbertsentenceembedding,
      title={Language-agnostic BERT Sentence Embedding},
      author={Fangxiaoyu Feng and Yinfei Yang and Daniel Cer and Naveen Arivazhagan and Wei Wang},
      year={2020},
      eprint={2007.01852},
      archivePrefix={arXiv},
      primaryClass={cs.CL},
      url={https://arxiv.org/abs/2007.01852},
}
"""


def _self_check_loss() -> None:
    """Check the margin hits only the positive, and both directions are summed."""
    source = F.normalize(torch.tensor([[1.0, 0.0], [0.0, 1.0]]), dim=-1)
    target = F.normalize(torch.tensor([[1.0, 0.0], [0.0, 1.0]]), dim=-1)
    loss = _local_bidirectional_ams_loss(source, target, source, target, scale=10.0, margin=0.3, offset=0)

    scores = cos_sim(source, target) * 10.0
    scores = scores - torch.eye(2) * 0.3
    expected = F.cross_entropy(scores, torch.arange(2)) + F.cross_entropy(scores.T, torch.arange(2))
    if not torch.allclose(loss, expected):
        raise RuntimeError(f"AMS loss self-check failed: {loss.item()} vs {expected.item()}")

    # A positive logit must be margin below the unpenalized cosine, so a perfect
    # match is not a free zero-loss point.
    perfect = cos_sim(source, target) * 10.0
    penalized = perfect - torch.eye(2) * 0.3
    if not torch.allclose(penalized.diag(), perfect.diag() - 0.3):
        raise RuntimeError("AMS margin was not applied on the diagonal")
    logging.info("AMS loss self-check passed (scale=10, margin=0.3, bidirectional sum).")


def setup_logging() -> None:
    os.makedirs("logs", exist_ok=True)
    logging.basicConfig(
        format="%(asctime)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        level=logging.INFO,
        handlers=[logging.StreamHandler(), logging.FileHandler(f"logs/{RUN_NAME}.log")],
        force=True,
    )
    for noisy in ("httpx", "httpcore", "huggingface_hub", "urllib3", "filelock", "fsspec"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if torch.cuda.is_available():
        torch.set_float32_matmul_precision("high")


def batch_size_for_device() -> int:
    if not torch.cuda.is_available():
        return 4
    vram = torch.cuda.get_device_properties(0).total_memory
    if vram >= 20 * 1024**3:
        return 32
    if vram >= 10 * 1024**3:
        return 16
    return 8


def load_parallel_data():
    """Load (english, non_english) bitext. Returns train rows and per-language eval lists."""
    per_lang_cap = 64 if SMOKE_TEST else MAX_SENTENCES_PER_LANGUAGE
    eval_cap = 16 if SMOKE_TEST else EVAL_SENTENCES_PER_LANGUAGE
    languages = TARGET_LANGUAGES[:2] if SMOKE_TEST else TARGET_LANGUAGES

    train_parts = []
    eval_pairs: dict[str, tuple[list[str], list[str]]] = {}
    for tgt in languages:
        subset = f"{SOURCE_LANGUAGE}-{tgt}"
        try:
            ds = load_dataset(PARALLEL_DATASET, subset, split="train")
        except Exception as exc:
            logging.error(f"Could not load {PARALLEL_DATASET}/{subset}: {exc}")
            continue
        columns = ds.column_names
        if "english" not in columns or "non_english" not in columns:
            raise RuntimeError(f"{subset} columns {columns} are not (english, non_english)")
        ds = ds.select_columns(["english", "non_english"])
        ds = ds.filter(
            lambda row: bool(row["english"] and row["english"].strip())
            and bool(row["non_english"] and row["non_english"].strip())
        )
        n_eval = min(eval_cap, max(1, len(ds) // 10))
        split = ds.train_test_split(test_size=n_eval, shuffle=True, seed=12)
        train_ds, eval_ds = split["train"], split["test"]
        if len(train_ds) > per_lang_cap:
            train_ds = train_ds.select(range(per_lang_cap))
        train_parts.append(train_ds)
        eval_pairs[subset] = (list(eval_ds["english"]), list(eval_ds["non_english"]))
        logging.info(f"  {subset}: train {len(train_ds):,} | eval {len(eval_ds):,}")

    if not train_parts:
        raise SystemExit(f"No language subsets loaded from {PARALLEL_DATASET}.")
    train_dataset = concatenate_datasets(train_parts).shuffle(seed=12)
    return train_dataset, eval_pairs


def build_model() -> SentenceTransformer:
    transformer = Transformer(MODEL_NAME, max_seq_length=MAX_SEQ_LENGTH)
    pooling = Pooling(transformer.get_embedding_dimension(), pooling_mode="cls")
    model = SentenceTransformer(
        modules=[transformer, pooling, Normalize()],
        model_card_data=SentenceTransformerModelCardData(
            language=["en", *TARGET_LANGUAGES],
            license="apache-2.0",
            model_name="LaBSE-style mBERT dual encoder (additive margin softmax)",
        ),
    )
    model.max_seq_length = MAX_SEQ_LENGTH
    return model


def build_evaluator(eval_pairs: dict[str, tuple[list[str], list[str]]]) -> SequentialEvaluator:
    """Bitext retrieval accuracy, the paper's Tatoeba / UN P@1 style metric."""
    evaluators = [
        TranslationEvaluator(
            source_sentences=src,
            target_sentences=tgt,
            name=name,
            batch_size=16,
            show_progress_bar=False,
            write_csv=not SMOKE_TEST,
        )
        for name, (src, tgt) in eval_pairs.items()
    ]
    return SequentialEvaluator(evaluators, main_score_function=lambda scores: float(sum(scores) / len(scores)))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--eval-only",
        type=str,
        default=None,
        help="Skip training; load this saved model and run only the evaluator.",
    )
    cli, _ = parser.parse_known_args()

    setup_logging()
    _self_check_loss()

    if SMOKE_TEST:
        logging.info("SMOKE_TEST=1: two languages, tiny slices, max_steps=1, no Hub push")

    logging.info(f"Loading bitext from {PARALLEL_DATASET}")
    train_dataset, eval_pairs = load_parallel_data()
    logging.info(f"  train total: {len(train_dataset):,}")
    evaluator = build_evaluator(eval_pairs)

    if cli.eval_only:
        logging.info(f"Eval-only mode: loading model from {cli.eval_only}")
        model = SentenceTransformer(cli.eval_only)
        with autocast_ctx():
            result = evaluator(model)
        logging.info(f"score={result[evaluator.primary_metric]:.4f}")
        return

    logging.info(f"Building dual encoder from {MODEL_NAME} (CLS + l2 norm, max_seq_length={MAX_SEQ_LENGTH})")
    model = build_model()

    distributed = torch.distributed.is_available() and torch.distributed.is_initialized() and torch.distributed.get_world_size() > 1
    loss = AdditiveMarginSoftmaxLoss(
        model,
        scale=SCALE,
        margin=MARGIN,
        gather_across_devices=distributed,
    )

    logging.info("Baseline bitext retrieval (before training):")
    with autocast_ctx():
        baseline_eval = evaluator(model)[evaluator.primary_metric]
    metric_key = f"eval_{evaluator.primary_metric}"
    logging.info(f"baseline {metric_key}={baseline_eval:.4f}")

    per_device_batch = batch_size_for_device()
    if per_device_batch > len(train_dataset):
        per_device_batch = max(2, len(train_dataset) // 2)
    learning_rate = PAPER_LR * (per_device_batch / PAPER_GLOBAL_BATCH)
    use_bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()
    use_fp16 = torch.cuda.is_available() and not use_bf16
    logging.info(
        "Paper lr %.0e at batch %d, scaled to %.3e at batch %d",
        PAPER_LR,
        PAPER_GLOBAL_BATCH,
        learning_rate,
        per_device_batch,
    )

    args = SentenceTransformerTrainingArguments(
        output_dir=OUTPUT_DIR,
        num_train_epochs=1,
        max_steps=1 if SMOKE_TEST else -1,
        per_device_train_batch_size=per_device_batch,
        per_device_eval_batch_size=per_device_batch,
        learning_rate=learning_rate,
        weight_decay=0.01,
        warmup_steps=0.1,
        lr_scheduler_type="linear",
        bf16=use_bf16,
        fp16=use_fp16,
        batch_sampler=BatchSamplers.NO_DUPLICATES,
        eval_strategy="steps",
        eval_steps=0.1,
        save_strategy="steps",
        save_steps=0.1,
        save_total_limit=2,
        logging_steps=0.01,
        logging_first_step=True,
        load_best_model_at_end=True,
        metric_for_best_model=metric_key,
        greater_is_better=True,
        report_to="none" if SMOKE_TEST else "trackio",
        run_name=RUN_NAME,
        seed=12,
        gradient_checkpointing=torch.cuda.is_available(),
    )

    trainer = SentenceTransformerTrainer(
        model=model,
        args=args,
        train_dataset=train_dataset,
        loss=loss,
        evaluator=evaluator,
    )
    if not SMOKE_TEST:
        log_trackio_dashboard()
    trainer.train()

    logging.info("Post-training bitext retrieval:")
    with autocast_ctx():
        score = evaluator(model)[evaluator.primary_metric]
    delta = score - baseline_eval
    verdict = "WIN" if delta >= 0.005 else "MARGINAL" if delta >= 0 else "REGRESSION"
    logging.info(f"VERDICT: {verdict} | score={score:.4f} | baseline={baseline_eval:.4f} | delta={delta:+.4f}")

    final_dir = f"{OUTPUT_DIR}/final"
    model.save_pretrained(final_dir)
    logging.info(f"Saved final model to {final_dir}")

    if SMOKE_TEST:
        logging.info("SMOKE_TEST=1: skipping Hub push")
        return

    try:
        commit_url = model.push_to_hub(RUN_NAME)
        logging.info(f"Pushed model to {commit_url.rsplit('/commit/', 1)[0]}")
    except Exception:
        import traceback

        logging.error(f"Hub push failed:\n{traceback.format_exc()}")


if __name__ == "__main__":
    main()
