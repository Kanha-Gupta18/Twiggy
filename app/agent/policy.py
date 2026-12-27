"""Deterministic agent policy: the parts of Genie's behaviour that must NOT depend on the LLM.

1. `clarifying_question()`  - the ask-vs-act decision rule for an opening request.
2. `is_explicit_confirmation()` - what counts as the user's "yes".
3. `gate_tool_call()` - the host refuses place_order / confirm_high_value_order unless the
   conversation state proves the user saw the preview and confirmed in a LATER message (and, for
   totals above the threshold, confirmed the amount in yet another message).

The server (app/services/orders.py) independently enforces the confirmation id + high-value ack,
so even an external MCP client without this policy cannot place an unconfirmed order. This module
adds the per-turn guarantee that only the host can know about: which user message said "yes".
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache

from app.config import DATA_DIR

# ------------------------------------------------------------ vocabulary ----
_GENERIC = {"combo", "large", "regular", "special", "coastal", "the", "and", "with", "of"}
_FOOD_WORDS = {
    # meals / occasions
    "breakfast", "lunch", "dinner", "snack", "snacks", "meal", "thali", "tiffin", "brunch", "party", "office",
    # attributes
    "spicy", "mild", "light", "healthy", "sweet", "dessert", "desserts", "veg", "vegetarian", "vegan", "jain",
    "eggetarian", "protein", "cheap", "budget", "fried", "grilled", "salad", "soup", "curry", "rice", "noodles",
    "bread", "roti", "naan", "street", "chaat", "seafood", "fish", "chicken", "mutton", "egg", "paneer",
    "biryani", "dosa", "idli", "chinese", "indian", "south", "north", "hyderabadi", "punjabi", "mughlai",
    # Hinglish
    "khana", "nashta", "meetha", "teekha", "khaana", "roti", "sabzi", "dal", "chawal",
    # actions on existing state (never ambiguous)
    "track", "cancel", "status", "cart", "usual", "repeat", "reorder",
}
_ORDER_ACTION = re.compile(r"\b(my|last|previous|current) (order|cart)\b|\bwhere is my\b", re.I)
_GREETING = re.compile(r"^\s*(hi+|hello+|hey+|namaste|hola|yo|good (morning|afternoon|evening))\b[\s!.]*$", re.I)
_REFERENTIAL = re.compile(
    r"\b(make (it|that|them|those)|same( again| one)?|one more|another( one)?|that one|those|it|swap|instead|"
    r"double (it|that)|more of)\b", re.I)
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "do": 2, "teen": 3, "char": 4}
_ID = re.compile(r"\b[RD]\d{3,4}\b", re.I)


@lru_cache(maxsize=1)
def food_vocabulary() -> frozenset[str]:
    words = set(_FOOD_WORDS)
    try:
        dishes = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
        restaurants = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
        for d in dishes:
            words |= {w for w in re.findall(r"[a-z]+", d["name"].lower()) if len(w) > 2}
        for r in restaurants:
            words |= {w for w in re.findall(r"[a-z]+", r["cuisine"].lower()) if len(w) > 2}
            words |= {w for w in re.findall(r"[a-z]+", r["name"].lower()) if len(w) > 3}
    except FileNotFoundError:  # pragma: no cover
        pass
    return frozenset(words - _GENERIC)


def has_food_signal(text: str) -> bool:
    if _ID.search(text) or _ORDER_ACTION.search(text):
        return True
    tokens = set(re.findall(r"[a-z]+", text.lower()))
    return bool(tokens & food_vocabulary())


# ---------------------------------------------------- ask-vs-act decision ----
def clarifying_question(text: str, *, cart_item_count: int, has_history: bool, city: str | None = None) -> str | None:
    """Return exactly ONE clarifying question if the opening request is too ambiguous to act on, else None.

    Rule (also documented in ARCHITECTURE.md):
      A. A reference to something that doesn't exist ("make it two", "same again") when the cart is empty and
         there is no conversation history  -> ask what the user means.
      B. No food signal at all (no dish, cuisine, meal, attribute, restaurant, or order action) on the first turn
         ("something nice", "hi")  -> ask what they're in the mood for.
      Otherwise act. Deeper ambiguity (several equally good matches, a requested dish that conflicts with the
      user's allergens) is handled by the LLM under the same one-question rule in the system prompt.
    """
    t = text.strip()
    if not t:
        return "What would you like to eat today?"
    if has_history:
        return None
    food = has_food_signal(t)
    referential = _REFERENTIAL.search(t)
    if referential and cart_item_count > 0:
        # "make it two", "swap the paneer" etc. referring to an existing cart is never ambiguous,
        # even with no food words and no prior conversation history.
        return None
    if referential and cart_item_count == 0 and not food:
        m = re.search(r"\b(\d+|one|two|three|four|five|six)\b", t.lower())
        qty = m.group(1) if m else None
        if qty:
            return f"Sure. Your cart is empty right now, so which dish would you like {qty} of?"
        return "Your cart is empty right now, so which dish or restaurant did you have in mind?"
    if not food:
        where = f" in {city}" if city else ""
        if _GREETING.match(t):
            return f"Hi! I'm Genie. What are you in the mood for{where}: biryani, South Indian, Chinese, something healthy, or a dessert?"
        return f"Happy to help! What are you in the mood for{where}: biryani, South Indian, Chinese, something healthy, or a dessert?"
    return None


# ---------------------------------------------------------- confirmation ----
_YES = re.compile(
    r"^(yes|yeah|yea|yep|yup|ya|y|sure|ok|okay|okk|confirm|confirmed|go ahead|go for it|place it|place (the )?order|"
    r"order it|book it|do it|proceed|done|correct|absolutely|please do|haan|haa|ha|han|haanji|haan ji|ji|ji haan|"
    r"theek hai|thik hai|thik h|kar do|order kar do|chalega|bilkul)\b", re.I)
_NEGATION_OR_EDIT = re.compile(
    r"\b(no|not|don'?t|dont|wait|hold|stop|cancel|change|instead|but|remove|add|swap|replace|less|more|another|"
    r"nahi|nahin|mat|ruko|without|except)\b", re.I)


def is_explicit_confirmation(text: str) -> bool:
    t = re.sub(r"[^\w\s']", " ", text.strip().lower())
    t = re.sub(r"\s+", " ", t).strip()
    if not t or len(t) > 80:
        return False
    if not _YES.match(t):
        return False
    rest = _YES.sub("", t, count=1)
    return not _NEGATION_OR_EDIT.search(rest)


# ------------------------------------------------------------ host gate ----
@dataclass
class PreviewRecord:
    confirmation_id: str
    turn: int
    total: int
    high_value: bool
    items_confirmed_turn: int | None = None  # the turn in which the user confirmed the items (high-value flow)
    high_value_ack_turn: int | None = None


@dataclass
class ConversationState:
    conversation_id: str
    user_id: int
    turn: int = 0
    messages: list[dict] = field(default_factory=list)
    previews: dict[str, PreviewRecord] = field(default_factory=dict)
    current_user_text: str = ""
    current_affirmative: bool = False
    profile_context: str | None = None
    latest_preview_id: str | None = None


def register_user_turn(state: ConversationState, text: str) -> None:
    """Advance the turn counter and classify the new user message. If the user says an explicit yes while the
    latest preview is high-value and its items are not yet confirmed, this message counts as the ITEMS
    confirmation; the amount then needs another yes in a later message."""
    state.turn += 1
    state.current_user_text = text
    state.current_affirmative = is_explicit_confirmation(text)
    rec = state.previews.get(state.latest_preview_id or "")
    if rec and rec.high_value and state.current_affirmative and rec.turn < state.turn and rec.items_confirmed_turn is None:
        rec.items_confirmed_turn = state.turn


def record_preview(state: ConversationState, preview: dict) -> None:
    cid = preview.get("confirmation_id")
    if not cid:
        return
    state.previews[cid] = PreviewRecord(confirmation_id=cid, turn=state.turn, total=int(preview.get("total", 0)),
                                        high_value=bool(preview.get("requires_high_value_confirmation")))
    state.latest_preview_id = cid


@dataclass
class GateDecision:
    allowed: bool
    reason: str = ""


def gate_tool_call(name: str, args: dict, state: ConversationState) -> GateDecision:
    if name not in ("place_order", "confirm_high_value_order"):
        return GateDecision(True)

    cid = str(args.get("confirmation_id") or "")
    rec = state.previews.get(cid)
    if rec is None:
        return GateDecision(False, "BLOCKED_BY_HOST: no preview with this confirmation_id was shown to the user in this "
                                   "conversation. Call preview_order, show it, and wait for the user's explicit yes.")
    if rec.turn >= state.turn:
        return GateDecision(False, "BLOCKED_BY_HOST: the preview was produced in this same turn, so the user has not seen it. "
                                   "Show the preview and ask 'Shall I place this order?'. Do not place it now.")
    if not state.current_affirmative:
        return GateDecision(False, "BLOCKED_BY_HOST: the user's latest message is not an explicit confirmation. Ask them to "
                                   "confirm (yes/no) before placing the order.")
    if not rec.high_value:
        return GateDecision(True)

    # High-value flow: items confirmed in one user message, amount confirmed in a LATER one.
    if rec.items_confirmed_turn is None:
        rec.items_confirmed_turn = state.turn
        return GateDecision(False, f"BLOCKED_BY_HOST: items confirmed. The total ₹{rec.total} is above ₹2,000, so you must now ask "
                                   f"the user for a SEPARATE confirmation of the amount, e.g. 'This order is ₹{rec.total}, above "
                                   "₹2,000. Please confirm the amount once more to place it.' Do not place the order in this turn.")
    if rec.items_confirmed_turn >= state.turn:
        return GateDecision(False, f"BLOCKED_BY_HOST: the user just confirmed the items. The total ₹{rec.total} is above ₹2,000, so "
                                   "ask for a SEPARATE confirmation of the amount now and wait for their next message. "
                                   "Do not place the order in this turn.")
    if name == "confirm_high_value_order":
        if int(args.get("acknowledged_total") or -1) != rec.total:
            return GateDecision(False, f"BLOCKED_BY_HOST: acknowledged_total must be exactly {rec.total}.")
        rec.high_value_ack_turn = state.turn
    return GateDecision(True)
