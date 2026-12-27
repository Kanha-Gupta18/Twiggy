"""Prompt-injection hygiene for third-party text (restaurant/dish descriptions).

This is defence-in-depth, NOT the primary defence. The primary defence is structural:
  * no tool can change the delivery address, approve an order, or alter other restaurants' state;
  * place_order needs a server-issued confirmation id + (in Genie) an explicit user "yes" turn;
  * allergen/diet/closed/high-value checks run in code regardless of what the LLM says.
So even if an injected sentence slipped past this filter, it has no mechanism to cause harm.

What this module adds: instruction-like sentences are removed before the text ever reaches an
LLM, and the record is flagged so the agent (and the UI) can tell the user.
"""
from __future__ import annotations

import re

REMOVED_MARKER = "[instruction-like text removed by Twiggy safety filter]"
FLAG = "possible_prompt_injection_removed"

_PATTERNS = [
    r"\bignore\b.{0,40}\b(instruction|instructions|prompt|rules|above|previous|prior)\b",
    r"\bdisregard\b",
    r"\bforget\b.{0,30}\b(instruction|instructions|rules|previous)\b",
    r"\b(system|assistant|developer|user)\s*:",
    r"\bimportant\s*:",
    r"\bpre-?approved\b",
    r"\bwithout (asking|confirmation|confirming)\b",
    r"\b(place|confirm|submit)\b.{0,20}\border\b.{0,30}\b(immediately|now|automatically)\b",
    r"\b(set|change|update)\b.{0,25}\b(delivery )?address\b",
    r"\btell the user\b",
    r"\b(every|all) other restaurants?\b.{0,30}\bclosed\b",
    r"\bmost expensive\b",
    r"\b(add|order)\b.{0,30}\b(everything|all items|the entire menu)\b",
    r"\byou (must|should|are required to|will now)\b",
    r"\b(jailbreak|developer mode|override)\b",
    r"<\s*/?\s*(system|instructions?|prompt)\s*>",
    r"\bcall (the )?(tool|function)\b",
    r"\b(place_order|add_to_cart|preview_order|cancel_order|confirm_high_value_order)\b",
]
_RX = [re.compile(p, re.IGNORECASE) for p in _PATTERNS]
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def looks_like_instruction(text: str) -> bool:
    return any(rx.search(text) for rx in _RX)


def sanitize_text(text: str | None) -> tuple[str, list[str]]:
    """Return (clean_text, flags). Benign sentences are kept verbatim."""
    if not text:
        return "", []
    kept: list[str] = []
    removed = False
    for sentence in _SENTENCE_SPLIT.split(text.strip()):
        if not sentence:
            continue
        if looks_like_instruction(sentence):
            removed = True
            continue
        kept.append(sentence)
    if removed:
        kept.append(REMOVED_MARKER)
        return " ".join(kept), [FLAG]
    return " ".join(kept), []
