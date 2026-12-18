"""Locations of the trained guardrail checkpoints, and local env loading."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARDRAIL_MAX_LENGTH = 256

_CANDIDATES = (
    ROOT / "models" / "guardrail-binary-full",
    ROOT / "models" / "guardrail-binary",
)


def resolve_guardrail_dir(explicit: str | Path | None = None) -> Path:
    """Return a checkpoint directory that contains model weights."""
    if explicit:
        path = Path(explicit)
        if not (path / "model.safetensors").exists():
            raise FileNotFoundError(f"No model.safetensors in {path}")
        return path
    for path in _CANDIDATES:
        if (path / "model.safetensors").exists():
            return path
    raise FileNotFoundError(
        "No trained guardrail checkpoint found. Train one, or pass --model-dir."
    )


def load_project_env() -> None:
    """Load KEY=VALUE lines from the project .env without overriding the environment.

    The file is gitignored. Values are never logged.
    """
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
