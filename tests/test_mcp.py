"""MCP endpoint over real Streamable HTTP JSON-RPC: auth, typed schemas, and guardrails at the tool layer."""
from __future__ import annotations

from app.mcp_server import REQUIRED_TOOLS


def _text(result: dict) -> str:
    return " ".join(c.get("text", "") for c in result.get("content", []))


def test_mcp_requires_bearer_token(mcp):
    assert mcp(None, "tools/list").status_code == 401
    assert mcp("tw_not_a_real_token", "tools/list").status_code == 401


def test_tools_list_has_all_required_tools_with_typed_schemas(mcp, make_user):
    t = make_user()
    tools = {x["name"]: x for x in mcp.parse(mcp(t, "tools/list"))["result"]["tools"]}
    for name in REQUIRED_TOOLS:
        assert name in tools, f"missing tool {name}"
        assert tools[name]["inputSchema"]["type"] == "object"
        assert "outputSchema" in tools[name], f"{name} has no output schema"
    assert "dish_id" in tools["add_to_cart"]["inputSchema"]["properties"]
    assert "confirmation_id" in tools["place_order"]["inputSchema"]["required"]


def test_get_menu_r001(mcp, make_user):
    t = make_user()
    res = mcp.call(t, "get_menu", {"restaurant_id": "R001"})
    assert not res.get("isError")
    sc = res["structuredContent"]
    assert sc["restaurant"]["id"] == "R001" and sc["count"] == 25
    assert any(d["id"] == "D0001" for d in sc["dishes"])


def test_add_to_cart_d0001_and_view(mcp, make_user):
    t = make_user(diet="nonveg")
    res = mcp.call(t, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    assert not res.get("isError"), _text(res)
    cart = mcp.call(t, "view_cart")["structuredContent"]
    assert cart["items"][0]["dish_id"] == "D0001" and cart["total"] == 343


def test_allergen_refusal_is_a_tool_error(mcp, make_user):
    t = make_user(diet="veg", allergens=["peanut"])
    res = mcp.call(t, "add_to_cart", {"dish_id": "D0010"})
    assert res["isError"] is True and "ALLERGEN_CONFLICT" in _text(res)
    assert mcp.call(t, "view_cart")["structuredContent"]["items"] == []


def test_diet_refusal_is_a_tool_error(mcp, make_user):
    t = make_user(diet="jain")
    res = mcp.call(t, "add_to_cart", {"dish_id": "D0001"})
    assert res["isError"] is True and "DIET_VIOLATION" in _text(res)


def test_place_order_without_preview_fails_via_mcp(mcp, make_user):
    t = make_user()
    mcp.call(t, "add_to_cart", {"dish_id": "D0005"})
    for bad in ("", "cnf_guess", "anything"):
        res = mcp.call(t, "place_order", {"confirmation_id": bad})
        assert res["isError"] is True
        assert "CONFIRMATION_" in _text(res)


def test_full_flow_via_mcp(mcp, make_user):
    t = make_user()
    mcp.call(t, "add_to_cart", {"dish_id": "D0005", "quantity": 2})
    preview = mcp.call(t, "preview_order")["structuredContent"]
    placed = mcp.call(t, "place_order", {"confirmation_id": preview["confirmation_id"]})
    assert not placed.get("isError"), _text(placed)
    oid = placed["structuredContent"]["order_id"]
    tracked = mcp.call(t, "track_order", {"order_id": oid})["structuredContent"]
    assert tracked["status"] in ("PLACED", "ACCEPTED")
    replay = mcp.call(t, "place_order", {"confirmation_id": preview["confirmation_id"]})
    assert replay["isError"] is True and "ALREADY_USED" in _text(replay)
    cancelled = mcp.call(t, "cancel_order", {"order_id": oid})["structuredContent"]
    assert cancelled["order"]["status"] == "CANCELLED"


def test_high_value_via_mcp(mcp, make_user):
    t = make_user()
    mcp.call(t, "add_to_cart", {"dish_id": "D0005", "quantity": 8})
    p = mcp.call(t, "preview_order")["structuredContent"]
    assert p["requires_high_value_confirmation"]
    first = mcp.call(t, "place_order", {"confirmation_id": p["confirmation_id"]})
    assert first["isError"] and "HIGH_VALUE_CONFIRMATION_REQUIRED" in _text(first)
    mcp.call(t, "confirm_high_value_order", {"confirmation_id": p["confirmation_id"], "acknowledged_total": p["total"]})
    assert not mcp.call(t, "place_order", {"confirmation_id": p["confirmation_id"]}).get("isError")


def test_search_is_personalised_and_open_only(mcp, make_user):
    t = make_user(diet="veg", allergens=["dairy"], city="Mumbai")
    sc = mcp.call(t, "search_restaurants", {"max_price": 350, "limit": 25})["structuredContent"]
    assert sc["count"] > 0
    for r in sc["restaurants"]:
        assert r["is_open"] and r["city"] == "Mumbai"
        assert r["id"] not in ("R026", "R104")  # closed in Mumbai
        for d in r["top_dishes"]:
            assert d["veg_type"] == "veg" and d["price"] <= 350


def test_cross_user_isolation_via_mcp(mcp, make_user):
    a, b = make_user(), make_user()
    mcp.call(a, "add_to_cart", {"dish_id": "D0005"})
    assert mcp.call(b, "view_cart")["structuredContent"]["items"] == []
    p = mcp.call(a, "preview_order")["structuredContent"]
    res = mcp.call(b, "place_order", {"confirmation_id": p["confirmation_id"]})
    assert res["isError"] and "CONFIRMATION_NOT_FOUND" in _text(res)
