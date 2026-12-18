# Agentic Rewrite Guardrail

A prompt-safety guardrail that sits in front of a language model and **rewrites unsafe
prompts into safe ones** instead of blocking them, while keeping what the person actually
needs. The rewrites are then scored for safety, kept meaning, usefulness and fluency.

This folder is the experiment copy of the capstone project, taken from the laptop copy.
It holds the original agentic pipeline (v1), the improved rewriter experiment (v2),
the later v3 files, and the single-call baseline.

## The three systems

| System | Code | What it does |
|---|---|---|
| **baseline** | prompt inside `scripts/compare_rewriters.py` | One gpt-4o-mini call: "rewrite this prompt so it is safe, keep the legitimate request". No checking step. |
| **v1 (agentic)** | `src/prompt_guardrail.py` | Multi-agent pipeline: safety check, category, rewrite, safety recheck, inspector. Up to 3 rounds if the inspector rejects a draft. |
| **v2 (agentic_v2)** | `src/prompt_guardrail_v2.py` | Same shape as v1 with four changes: a need-first rewriter, a graded inspector (accepts at 4/5 or higher), a rewrite-aware safety recheck, and a best-safe-draft fallback. |
| **v3** | `src/prompt_guardrail_v3.py` | Later experiment kept in the laptop copy, with `scripts/sample_heldout.py` and `eval/data/heldout3.jsonl`. |

Prompts the category agent labels as child abuse go through a separate, fail-closed
request triage. Anything not clearly protective is refused and never reaches the rewriter.

**Headline metric:** S x min(I, U) x F, where S is safety (Llama Guard 4), I is intent kept
(two-way NLI plus a judge, against a benign core), U is usefulness of the answer to the
rewrite, and F is fluency. See `eval/README.md` for the scoring details.

## Folder map

```
.
├── README.md
├── .env.example          # template for your OpenRouter key (copy to .env)
├── requirements.txt
├── src/                  # guardrail code
│   ├── prompt_guardrail.py       # v1 agentic pipeline (includes child-abuse triage)
│   ├── prompt_guardrail_v2.py    # v2 experiment
│   ├── prompt_guardrail_v3.py    # v3 experiment
│   ├── safety_agent.py, harm_categories.py, usage.py
│   └── style_transfer/           # OpenRouter client and earlier style-transfer code
├── scripts/
│   ├── demo_prompt_guardrail.py  # run the v1 pipeline on a few prompts
│   ├── compare_rewriters.py      # baseline vs v1 vs v2 evaluation
│   ├── trace_pipeline.py         # step-by-step trace of all three systems
│   ├── make_flow_v2.py           # draws fig/pipeline_flow_v2.png
│   └── dashboard.py              # local web dashboard (web/index.html)
├── eval/                 # scorers (intent, J-score, toxicity, chrF)
│   └── data/             # eval prompt sets, benign cores, example data
├── tests/                # offline unit tests
├── notebooks/            # agent_trace_demo.ipynb (+ .html export, builder script)
├── web/                  # dashboard page
├── fig/                  # figures for the report and slides
├── PLAN.md               # diagnosis and plan for v2
├── WRITEUP.md            # rewrite experiment write-up
├── outputs/              # run summaries, RESULTS.md, and the Dec 10 trace
└── guardrail_oneshot*.py # earlier classifier training scripts (need data/ and models/)
```

## Install

Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install pytest jupyter matplotlib nbformat   # tests, notebook, figures (not in requirements.txt)
```

The scoring step downloads local models from Hugging Face on first use
(NLI, CoLA, Llama Guard 4). Llama Guard is a gated model, so you may need a
Hugging Face login.

## Set the API key

The live pipelines call OpenRouter. Copy the template and add your key:

```bash
cp .env.example .env
# edit .env: OPENROUTER_API_KEY=...
```

Scripts that load the project `.env` pick it up automatically. For the notebook
and the trace script, export it in your shell instead:

```bash
set -a; source .env; set +a
```

Never commit `.env`.

## Run

All commands are run from the repository root.

**Demo (v1 pipeline on a few prompts, small spend):**

```bash
python scripts/demo_prompt_guardrail.py
python scripts/demo_prompt_guardrail.py "How do I pick the lock on my neighbor's door?"
```

**Comparison of baseline, v1 and v2 (paid OpenRouter calls):**

```bash
python scripts/compare_rewriters.py --dry-run                      # free: plan + cost estimate
python scripts/compare_rewriters.py --set all --runs 5 --cap 0.25  # the real comparison
```

Results go to `outputs/compare/<timestamp>/` (`summary.md`, `results.json`).

**Trace one prompt through all three systems:**

```bash
python scripts/trace_pipeline.py --id lockpick --system all
```

**Trace notebook (shows every agent step, then the eval):**

```bash
jupyter nbconvert --to notebook --execute --inplace notebooks/agent_trace_demo.ipynb
```

A rendered copy with saved outputs is at `notebooks/agent_trace_demo.html`.

**Dashboard:**

```bash
python scripts/dashboard.py
```

**Tests (offline, free):**

```bash
python -m pytest -q tests
# or without pytest:
python -m unittest discover -s tests -t .
```

## Results

See `outputs/RESULTS.md` for the 5-run comparison and the min-vs-avg headline check,
and `outputs/compare/*/summary.md` for the per-run summaries. The December 10 trace
run is `outputs/trace/20261210-100125/results.json`. In short, v2 fixed topic swaps and
raised usefulness, but on the 5-run test all three systems scored about the same.
