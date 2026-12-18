#!/usr/bin/env python3
"""Build a stratified text/is_safe subset from the downloaded parquet shards."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
OUT_DIR = ROOT / "data" / "subset"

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

SPLIT_SIZES = {"train": 100_000, "validation": 10_000, "test": 10_000}
SEED = 42
COLUMNS = ["text", "is_safe"]


def resolve_raw_dir() -> Path:
    nested = RAW_DIR / "data"
    if nested.exists():
        return nested
    return RAW_DIR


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
    return pd.concat(parts, ignore_index=True).sample(frac=1.0, random_state=seed).reset_index(drop=True)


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
        df = load_split(raw_dir, filenames)
        sampled = stratified_sample(df, n, SEED)
        del df
        return sampled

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


def main() -> None:
    raw_dir = resolve_raw_dir()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    for split, filenames in SPLIT_FILES.items():
        print(f"Sampling {split} ({SPLIT_SIZES[split]:,} rows) from {len(filenames)} shard(s)...")
        sampled = sample_split(raw_dir, filenames, SPLIT_SIZES[split])
        out_path = OUT_DIR / f"{split}.parquet"
        sampled.to_parquet(out_path, index=False)
        counts = sampled["is_safe"].value_counts().to_dict()
        print(
            f"  wrote {out_path}  rows={len(sampled):,}  "
            f"safe={counts.get(True, 0):,}  unsafe={counts.get(False, 0):,}"
        )


if __name__ == "__main__":
    main()
