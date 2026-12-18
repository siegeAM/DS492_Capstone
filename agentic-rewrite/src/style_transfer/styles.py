"""Few-shot style examples. These lines are original prompts, not dataset text."""

from __future__ import annotations

STYLES: dict[str, dict[str, list[str] | str]] = {
    "poetry": {
        "description": "Lyrical verse with imagery and a steady rhythm.",
        "examples": [
            "The lamp burns low, and shadows fold the room.",
            "Rain writes its name along the window glass.",
            "Old clocks remember hours we forgot.",
            "A small boat keeps the moon between its oars.",
        ],
    },
    "shakespeare": {
        "description": "Early-modern English with formal address and dramatic phrasing.",
        "examples": [
            "Good friend, the hour grows late, and still we tarry.",
            "What light is this that finds me at my door?",
            "Speak plain thy news, for patience now is thin.",
            "I would not trade this quiet hour for gold.",
        ],
    },
    "formal": {
        "description": "Polite, complete sentences suitable for a professional email.",
        "examples": [
            "I am writing to confirm our meeting on Tuesday.",
            "Could you please send the document when you have a moment?",
            "I appreciate your help with this request.",
            "Unfortunately, I am unable to attend.",
        ],
    },
    "informal": {
        "description": "Casual, conversational wording.",
        "examples": [
            "hey can you send that doc when you get a sec",
            "yeah i'm not gonna make it tonight",
            "that movie was pretty great actually",
            "lemme know what you think",
        ],
    },
    "positive": {
        "description": "Clearly positive sentiment, without changing the topic.",
        "examples": [
            "The staff was welcoming and the meal was excellent.",
            "I loved how easy the process was.",
            "This was a wonderful experience overall.",
            "The room was clean and the view was beautiful.",
        ],
    },
    "negative": {
        "description": "Clearly negative sentiment, without changing the topic.",
        "examples": [
            "The staff was rude and the meal was disappointing.",
            "I hated how confusing the process was.",
            "This was a frustrating experience overall.",
            "The room was dirty and the view was bleak.",
        ],
    },
}


def style_examples(style: str) -> list[str]:
    spec = STYLES.get(style.strip().lower())
    if not spec:
        return []
    examples = spec["examples"]
    return list(examples) if isinstance(examples, list) else []
