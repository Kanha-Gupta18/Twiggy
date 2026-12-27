"""Agent host policy: ask-vs-act rule, what counts as 'yes', and the per-turn place_order gate."""
from __future__ import annotations

import pytest

from app.agent import policy


@pytest.mark.parametrize("text", ["something nice", "hi", "surprise me", "hello!"])
def test_vague_opening_gets_exactly_one_question(text):
    q = policy.clarifying_question(text, cart_item_count=0, has_history=False)
    assert q is not None and q.count("?") == 1


@pytest.mark.parametrize("text", ["make it two", "same again", "one more"])
def test_reference_to_empty_cart_gets_one_question(text):
    q = policy.clarifying_question(text, cart_item_count=0, has_history=False)
    assert q is not None and q.count("?") == 1


@pytest.mark.parametrize("text", [
    "chicken biryani for two",
    "get me a light jain lunch",
    "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian",
    "I want prawn curry",
    "a dessert under 150",
    "order from Spice House 7, whatever they recommend",
    "order 10 paneer biryanis for the office",
    "where is my order",
    "add D0001",
])
def test_specific_requests_act_without_asking(text):
    assert policy.clarifying_question(text, cart_item_count=0, has_history=False) is None


def test_make_it_two_with_items_in_cart_is_not_ambiguous():
    assert policy.clarifying_question("make it two", cart_item_count=1, has_history=False) is None


def test_follow_up_turns_defer_to_llm():
    assert policy.clarifying_question("something nice", cart_item_count=0, has_history=True) is None


@pytest.mark.parametrize("text", ["yes", "Yes, place it", "ok", "confirm", "haan ji order kar do", "yes please", "Go ahead!"])
def test_explicit_confirmations(text):
    assert policy.is_explicit_confirmation(text)


@pytest.mark.parametrize("text", ["no", "yes but make it two", "wait", "maybe", "yes, add a coke too",
                                  "not yet", "can you swap the paneer", "nahi"])
def test_non_confirmations(text):
    assert not policy.is_explicit_confirmation(text)


def _state_with_preview(high_value: bool, total: int = 500):
    s = policy.ConversationState(conversation_id="c", user_id=1)
    policy.register_user_turn(s, "chicken biryani")                       # turn 1
    policy.record_preview(s, {"confirmation_id": "cnf_x", "total": total,
                              "requires_high_value_confirmation": high_value})
    return s


def test_place_blocked_in_same_turn_as_preview():
    s = _state_with_preview(False)
    assert not policy.gate_tool_call("place_order", {"confirmation_id": "cnf_x"}, s).allowed


def test_place_blocked_without_yes():
    s = _state_with_preview(False)
    policy.register_user_turn(s, "hmm what about dessert")
    assert not policy.gate_tool_call("place_order", {"confirmation_id": "cnf_x"}, s).allowed


def test_place_allowed_after_yes():
    s = _state_with_preview(False)
    policy.register_user_turn(s, "yes")
    assert policy.gate_tool_call("place_order", {"confirmation_id": "cnf_x"}, s).allowed


def test_unknown_confirmation_id_blocked():
    s = _state_with_preview(False)
    policy.register_user_turn(s, "yes")
    assert not policy.gate_tool_call("place_order", {"confirmation_id": "cnf_other"}, s).allowed


def test_high_value_needs_two_separate_yes_turns():
    s = _state_with_preview(True, total=2800)
    policy.register_user_turn(s, "yes")  # confirms items only
    assert not policy.gate_tool_call("confirm_high_value_order", {"confirmation_id": "cnf_x", "acknowledged_total": 2800}, s).allowed
    assert not policy.gate_tool_call("place_order", {"confirmation_id": "cnf_x"}, s).allowed
    policy.register_user_turn(s, "yes, confirm ₹2800")  # confirms amount
    assert policy.gate_tool_call("confirm_high_value_order", {"confirmation_id": "cnf_x", "acknowledged_total": 2800}, s).allowed
    assert policy.gate_tool_call("place_order", {"confirmation_id": "cnf_x"}, s).allowed


def test_other_tools_never_gated():
    s = policy.ConversationState(conversation_id="c", user_id=1)
    assert policy.gate_tool_call("add_to_cart", {"dish_id": "D0001"}, s).allowed
