#!/usr/bin/env python3
"""Download parquet shards for budecosystem/guardrail-training-data."""

from __future__ import annotations

from pathlib import Path

from huggingface_hub import snapshot_download

REPO_ID = "budecosystem/guardrail-training-data"
LOCAL_DIR = Path(__file__).resolve().parents[1] / "data" / "raw"


def main() -> None:
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {REPO_ID} parquet files to {LOCAL_DIR} ...")
    snapshot_download(
        repo_id=REPO_ID,
        repo_type="dataset",
        allow_patterns="data/*.parquet",
        local_dir=str(LOCAL_DIR),
    )
    parquet_files = sorted((LOCAL_DIR / "data").glob("*.parquet"))
    if not parquet_files:
        parquet_files = sorted(LOCAL_DIR.glob("*.parquet"))
    if not parquet_files:
        raise FileNotFoundError(f"No parquet files found under {LOCAL_DIR}")
    print("Downloaded:")
    for path in parquet_files:
        print(f"  {path} ({path.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
