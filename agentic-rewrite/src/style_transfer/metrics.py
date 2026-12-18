"""Content metrics. Embedding similarity uses the cached DistilBERT, not SBERT."""

from __future__ import annotations

import math
import re
from collections import Counter

from src.style_transfer.checks import content_word_recall, missing_items, must_keep, retention

_TOKEN = re.compile(r"\w+|[^\w\s]", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return [token.lower() for token in _TOKEN.findall(text)]


def _ngrams(tokens: list[str], n: int) -> list[tuple[str, ...]]:
    return [tuple(tokens[index : index + n]) for index in range(len(tokens) - n + 1)]


# chrF / chrF++ (Popović 2015, 2017), matching sacreBLEU 2.x `CHRF` defaults:
# character order 6, word order 0 (chrF) or 2 (chrF++), beta 2, case kept,
# whitespace removed before character n-grams, effective-order averaging.
CHRF_CHAR_ORDER = 6
CHRF_WORD_ORDER = 0
CHRF_PP_WORD_ORDER = 2
CHRF_BETA = 2.0
_EPS = 1e-16
_PUNCTS = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


def _characters(text: str, whitespace: bool = False) -> str:
    """Drop whitespace unless asked. Popović (2015) tried counting spaces and dropped that variant."""
    return text if whitespace else "".join(text.split())


def _char_ngrams(chars: str, n: int) -> Counter[str]:
    if n < 1 or len(chars) < n:
        return Counter()
    return Counter(chars[i : i + n] for i in range(len(chars) - n + 1))


def chrf_words(text: str) -> list[str]:
    """chrF++ tokenization: split on whitespace, then split one leading or trailing
    punctuation mark off each multi-character word (chrF++.py / sacreBLEU rule)."""
    tokens: list[str] = []
    for word in text.split():
        if len(word) == 1:
            tokens.append(word)
        elif word[-1] in _PUNCTS:
            tokens += [word[:-1], word[-1]]
        elif word[0] in _PUNCTS:
            tokens += [word[0], word[1:]]
        else:
            tokens.append(word)
    return tokens


def _word_ngrams(tokens: list[str], n: int) -> Counter[str]:
    return Counter(" ".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1))


def _all_ngrams(text: str, char_order: int, word_order: int, whitespace: bool) -> list[Counter[str]]:
    chars = _characters(text, whitespace)
    grams = [_char_ngrams(chars, n) for n in range(1, char_order + 1)]
    if word_order > 0:
        words = chrf_words(text)
        grams.extend(_word_ngrams(words, n) for n in range(1, word_order + 1))
    return grams


def _check_chrf_args(max_n: int, beta: float, word_order: int) -> None:
    if max_n < 1:
        raise ValueError("max_n must be at least 1")
    if beta <= 0:
        raise ValueError("beta must be positive")
    if word_order < 0:
        raise ValueError("word_order must be zero or more")


def _as_refs(reference: str | list[str] | tuple[str, ...]) -> list[str]:
    refs = [reference] if isinstance(reference, str) else [r for r in reference if r is not None]
    if not refs:
        raise ValueError("at least one reference is required")
    return refs


def _order_stats(hyp: list[Counter[str]], ref: list[Counter[str]]) -> list[tuple[int, int, int]]:
    """Per order: clipped matches, hypothesis n-gram count, reference n-gram count.

    As in chrF++.py and sacreBLEU, hypothesis n-grams of an order the reference
    cannot form are not counted, so that order drops out of the average.
    """
    stats: list[tuple[int, int, int]] = []
    for hyp_counts, ref_counts in zip(hyp, ref):
        overlap = sum(min(count, ref_counts[gram]) for gram, count in hyp_counts.items() if gram in ref_counts)
        hyp_total = sum(hyp_counts.values()) if ref_counts else 0
        stats.append((overlap, hyp_total, sum(ref_counts.values())))
    return stats


def _chrf_from_counts(stats: list[tuple[int, int, int]], beta: float, eps_smoothing: bool = False) -> float:
    """Equation (1) of Popović (2015): F-beta of precision and recall, each an
    arithmetic mean over n-gram orders.

    Default: only orders with n-grams on both sides enter the mean (sacreBLEU's
    effective order). `eps_smoothing=True` averages per-order F scores with
    1e-16 for empty orders, as in the original chrF++.py. Returns [0, 1].
    """
    factor = beta * beta
    eps_total = 0.0
    precision = recall = 0.0
    effective = 0
    for overlap, hyp, ref in stats:
        p = overlap / hyp if hyp > 0 else _EPS
        r = overlap / ref if ref > 0 else _EPS
        denom = factor * p + r
        eps_total += ((1 + factor) * p * r / denom) if denom > 0 else _EPS
        if hyp > 0 and ref > 0:
            precision += p
            recall += r
            effective += 1
    if eps_smoothing:
        return eps_total / len(stats) if stats else 0.0
    if effective == 0:
        return 0.0
    precision /= effective
    recall /= effective
    if precision + recall == 0:
        return 0.0
    return (1.0 + factor) * precision * recall / (factor * precision + recall)


def chrf_statistics(
    hypothesis: str,
    references: str | list[str],
    max_n: int = CHRF_CHAR_ORDER,
    beta: float = CHRF_BETA,
    word_order: int = CHRF_WORD_ORDER,
    whitespace: bool = False,
    lowercase: bool = False,
    eps_smoothing: bool = False,
) -> list[tuple[int, int, int]]:
    """Statistics against the best-scoring reference (sacreBLEU's multi-reference rule)."""
    _check_chrf_args(max_n, beta, word_order)
    refs = _as_refs(references)
    if lowercase:
        hypothesis = hypothesis.lower()
        refs = [ref.lower() for ref in refs]
    hyp_grams = _all_ngrams(hypothesis, max_n, word_order, whitespace)
    best: list[tuple[int, int, int]] = []
    best_score = -1.0
    for ref in refs:
        stats = _order_stats(hyp_grams, _all_ngrams(ref, max_n, word_order, whitespace))
        score = _chrf_from_counts(stats, beta, eps_smoothing)
        if score > best_score:
            best, best_score = stats, score
    return best


def chrf(
    hypothesis: str,
    reference: str | list[str],
    max_n: int = CHRF_CHAR_ORDER,
    beta: float = CHRF_BETA,
    word_order: int = CHRF_WORD_ORDER,
    whitespace: bool = False,
    lowercase: bool = False,
    eps_smoothing: bool = False,
) -> float:
    """Sentence chrF (Popović, 2015) in [0, 1]. Defaults equal sacreBLEU chrF2.

    Character n-grams of order 1..max_n are counted with clipped overlap.
    Whitespace is not a character. `reference` may be a list; the best one is used.
    Multiply by 100 to compare with sacreBLEU's `sentence_chrf`.
    """
    stats = chrf_statistics(
        hypothesis, reference, max_n, beta, word_order, whitespace, lowercase, eps_smoothing
    )
    return _chrf_from_counts(stats, beta, eps_smoothing)


def chrf3(hypothesis: str, reference: str | list[str], max_n: int = CHRF_CHAR_ORDER) -> float:
    """chrF3: the 2015 paper's best variant, recall weighted three times precision."""
    return chrf(hypothesis, reference, max_n=max_n, beta=3.0)


def chrf_pp(
    hypothesis: str,
    reference: str | list[str],
    max_n: int = CHRF_CHAR_ORDER,
    beta: float = CHRF_BETA,
    word_order: int = CHRF_PP_WORD_ORDER,
    **kwargs,
) -> float:
    """chrF++ (Popović, 2017): chrF plus word unigrams and bigrams, averaged together."""
    return chrf(hypothesis, reference, max_n=max_n, beta=beta, word_order=word_order, **kwargs)


def corpus_chrf(
    hypotheses: list[str],
    references: list[str] | list[list[str]],
    max_n: int = CHRF_CHAR_ORDER,
    beta: float = CHRF_BETA,
    word_order: int = CHRF_WORD_ORDER,
    whitespace: bool = False,
    lowercase: bool = False,
    eps_smoothing: bool = False,
) -> float:
    """System-level chrF in [0, 1]. Per-sentence statistics (best reference) are
    summed over the corpus, then averaged over orders, as in sacreBLEU.

    `references[i]` is the reference (or list of references) for `hypotheses[i]`.
    """
    if len(hypotheses) != len(references):
        raise ValueError("hypotheses and references must have the same length")
    _check_chrf_args(max_n, beta, word_order)
    if not hypotheses:
        return 0.0
    totals = [(0, 0, 0)] * (max_n + word_order)
    for hypothesis, reference in zip(hypotheses, references):
        stats = chrf_statistics(
            hypothesis, reference, max_n, beta, word_order, whitespace, lowercase, eps_smoothing
        )
        totals = [
            (a[0] + b[0], a[1] + b[1], a[2] + b[2]) for a, b in zip(totals, stats)
        ]
    return _chrf_from_counts(totals, beta, eps_smoothing)


def corpus_chrf_pp(hypotheses: list[str], references, **kwargs) -> float:
    kwargs.setdefault("word_order", CHRF_PP_WORD_ORDER)
    return corpus_chrf(hypotheses, references, **kwargs)


def sentence_bleu(hypothesis: str, reference: str, max_n: int = 4) -> float:
    """Sentence BLEU with add-one smoothing. Identical strings score 1."""
    hyp = _tokens(hypothesis)
    ref = _tokens(reference)
    if not hyp or not ref:
        return 0.0
    precisions: list[float] = []
    for n in range(1, max_n + 1):
        hyp_n = _ngrams(hyp, n)
        if not hyp_n:
            precisions.append(0.0)
            continue
        ref_counts = Counter(_ngrams(ref, n))
        overlap = sum(min(count, ref_counts[gram]) for gram, count in Counter(hyp_n).items())
        precisions.append((overlap + 1) / (len(hyp_n) + 1))
    if any(precision <= 0 for precision in precisions):
        return 0.0
    geo = math.exp(sum(math.log(precision) for precision in precisions) / max_n)
    brevity = 1.0 if len(hyp) >= len(ref) else math.exp(1 - (len(ref) / len(hyp)))
    return brevity * geo


class DistilBertSimilarity:
    """Mean-pooled cosine similarity from the already cached base DistilBERT."""

    def __init__(self) -> None:
        self._model = None
        self._tokenizer = None

    def _load(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import AutoModel, AutoTokenizer

        self._torch = torch
        self._tokenizer = AutoTokenizer.from_pretrained("distilbert-base-uncased")
        self._model = AutoModel.from_pretrained("distilbert-base-uncased")
        self._model.eval()

    def __call__(self, left: str, right: str) -> float:
        self._load()
        return float(
            self._torch.nn.functional.cosine_similarity(
                self._vector(left).unsqueeze(0),
                self._vector(right).unsqueeze(0),
            ).item()
        )

    def _vector(self, text: str):
        assert self._tokenizer is not None and self._model is not None
        batch = self._tokenizer(
            text, return_tensors="pt", truncation=True, max_length=256
        )
        with self._torch.no_grad():
            hidden = self._model(**batch).last_hidden_state
        mask = batch["attention_mask"].unsqueeze(-1).to(hidden.dtype)
        summed = (hidden * mask).sum(dim=1)
        counts = mask.sum(dim=1).clamp(min=1)
        return (summed / counts)[0]


def score_pair(source: str, output: str, embed=None) -> dict:
    cosine = None if embed is None else float(embed(source, output))
    self_bleu = sentence_bleu(output, source)
    parts = [value for value in (cosine, self_bleu) if value is not None]
    return {
        "self_bleu": self_bleu,
        "embedding_cosine": cosine,
        "paper_content_score": sum(parts) / len(parts) if parts else None,
        "must_keep": must_keep(source),
        "missing": missing_items(source, output),
        "retention": retention(source, output),
        "content_word_recall": content_word_recall(source, output),
    }
