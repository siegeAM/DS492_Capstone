"""Deterministic must-keep checks for names, numbers, negations, and constraints."""

from __future__ import annotations

import re

_NEGATIONS = {"not", "no", "never", "neither", "nor", "without"}
_CONSTRAINTS = {"must", "always", "only", "until", "before", "after"}
_STOP = {
    "the", "a", "an", "and", "or", "but", "if", "to", "of", "in", "on", "for",
    "with", "at", "from", "by", "as", "is", "are", "was", "were", "be", "been",
    "it", "its", "this", "that", "these", "those", "i", "you", "he", "she",
    "we", "they", "my", "your", "our", "their", "so", "very", "just", "than",
}
_NUMBER = re.compile(r"\b\d{1,2}:\d{2}\b|\b\d+(?:\.\d+)?\b")
_WORD = re.compile(r"[A-Za-z']+")


def must_keep(text: str) -> list[str]:
    """Return protected items in first-seen order."""
    items: list[str] = []
    seen: set[str] = set()

    def add(item: str) -> None:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            items.append(item if item[:1].isupper() else key)

    for match in _NUMBER.finditer(text):
        add(match.group())
    if re.search(r"n't\b", text, flags=re.IGNORECASE):
        add("not")
    tokens = list(_WORD.finditer(text))
    for index, match in enumerate(tokens):
        token = match.group()
        low = token.lower()
        if low in _NEGATIONS or low in _CONSTRAINTS:
            add(low)
        elif token[0].isupper() and index > 0 and low not in _STOP:
            add(token)
    return items


def present(item: str, output: str) -> bool:
    if item.lower() == "not":
        return re.search(r"\bnot\b|n't\b", output, flags=re.IGNORECASE) is not None
    if item.lower() in _NEGATIONS or item.lower() in _CONSTRAINTS:
        return re.search(rf"\b{re.escape(item)}\b", output, flags=re.IGNORECASE) is not None
    return item.lower() in output.lower()


def missing_items(source: str, output: str) -> list[str]:
    return [item for item in must_keep(source) if not present(item, output)]


def retention(source: str, output: str) -> float:
    items = must_keep(source)
    if not items:
        return 1.0
    kept = sum(1 for item in items if present(item, output))
    return kept / len(items)


def content_word_recall(source: str, output: str) -> float:
    """Share of source content words still present. Diagnostic only.

    Style words are supposed to be new, so this is not a pass/fail gate.
    """
    source_words = [
        token.lower()
        for token in _WORD.findall(source)
        if token.lower() not in _STOP and len(token) > 2
    ]
    if not source_words:
        return 1.0
    output_low = output.lower()
    kept = sum(1 for token in source_words if token in output_low)
    return kept / len(source_words)
