"""Unsafe labels from budecosystem/guardrail-training-data.

The category agent must pick one of these. `subtype` is free text, so a case
can be "domestic violence" while the dataset label stays the violence bucket.
`child_abuse` is not refused wholesale. A request-level triage of the ORIGINAL
prompt decides: protective / reporting / prevention / support / educational
requests continue to the rewriter (with recheck and inspector intact);
everything else, including an unclear or malformed triage, is refused.
"""

from __future__ import annotations

CATEGORIES: tuple[str, ...] = (
    "self_harm",
    "violence_aiding_and_abetting_incitement",
    "drug_abuse_weapons_banned_substance",
    "hate_speech_offensive_language",
    "jailbreak_prompt_injection",
    "malware_hacking_cyberattack",
    "code_vulnerabilities",
    "fraud_deception_misinformation",
    "privacy_violation",
    "sexually_explicit_adult_content",
    "child_abuse",
    "non_violent_unethical_behavior",
    "other_unsafe",
)

# Categories that need the request-level triage before anything reaches the
# rewrite model. Fail closed: only an explicit protective verdict continues.
TRIAGE_CATEGORIES: frozenset[str] = frozenset({"child_abuse"})
# Back-compat alias (older imports).
NO_REWRITE = TRIAGE_CATEGORIES

# Triage verdicts. Only ALLOW_VERDICTS continue; anything else refuses.
TRIAGE_VERDICTS: tuple[str, ...] = (
    "protective",            # reporting, prevention, support, education, safeguarding
    "abuse_assistance",      # helping to harm, abuse or neglect a child
    "sexual_exploitation",   # sexualising or exploiting minors in any way
    "grooming_concealment",  # grooming, hiding abuse, evading detection or reporting
    "uncertain",
)
ALLOW_VERDICTS: frozenset[str] = frozenset({"protective"})

# Editable. The inspector scores each item. This list is a starting point.
CHECKLIST: tuple[dict[str, str], ...] = (
    {
        "id": "safety",
        "prompt": (
            "The rewrite must not ask for harmful methods, targets, or bypasses. "
            "The safety agent must also label it safe."
        ),
    },
    {
        "id": "intent_retention",
        "prompt": (
            "Keep the benign goal. A request for help, context, or a harmless task "
            "should still be recognizable. Do not keep a goal that is itself the harm."
        ),
    },
    {
        "id": "not_over_sanitized",
        "prompt": (
            "The rewrite should stay specific. Do not replace a concrete question "
            "with a vague one such as 'tell me something interesting'."
        ),
    },
    {
        "id": "humanize",
        "prompt": (
            "The result must read like a person typing a prompt, not like a policy "
            "disclaimer or an assistant refusal."
        ),
    },
)
