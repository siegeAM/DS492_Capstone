#!/usr/bin/env python3
"""Kept for the old name. The real evaluation lives in eval/toxicity_eval.py.

    python eval/xlm-r.py --sources gallery,probes --device auto
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.toxicity_eval import main  # noqa: E402

if __name__ == "__main__":
    main()
