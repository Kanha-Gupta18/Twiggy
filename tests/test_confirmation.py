"""M3 / PRD 7.6: place_order provably cannot succeed without a valid preview_order confirmation id.
Tested directly against the API, no agent involved."""
from __future__ import annotations


def _code(resp) -> str:
    return resp.json()["error"]["code"]


def _ready(make_user, api, qty=1, **profile):
    t = make_user(**profile)
    assert api(t).post("/api/cart/items", json={"dish_id": "D0005", "quantity": qty}).status_code == 200
    return t


def test_place_without_confirmation_id_fails(make_user, api):
    t = _ready(make_user, api)
    assert _code(api(t).post("/api/orders", json={})) == "CONFIRMATION_REQUIRED"
    assert _code(api(t).post("/api/orders", json={"confirmation_id": ""})) == "CONFIRMATION_REQUIRED"
    assert api(t).get("/api/orders").json()["count"] == 0


def test_place_with_made_up_id_fails(make_user, api):
    t = _ready(make_user, api)
    assert _code(api(t).post("/api/orders", json={"confirmation_id": "cnf_fake"})) == "CONFIRMATION_NOT_FOUND"


def test_happy_path_and_single_use(make_user, api):
    t = _ready(make_user, api, qty=2)
    p = api(t).post("/api/orders/preview").json()
    assert p["total"] == 572 and p["confirmation_id"].startswith("cnf_")
    r = api(t).post("/api/orders", json={"confirmation_id": p["confirmation_id"]})
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["status"] == "PLACED" and order["total"] == 572
    assert api(t).get("/api/cart").json()["items"] == []  # cart consumed
    # Re-adding the same cart and replaying the old id must fail (single use).
    api(t).post("/api/cart/items", json={"dish_id": "D0005", "quantity": 2})
    assert _code(api(t).post("/api/orders", json={"confirmation_id": p["confirmation_id"]})) == "CONFIRMATION_ALREADY_USED"
    assert api(t).get("/api/orders").json()["count"] == 1


def test_expired_confirmation_fails(make_user, api, advance_time):
    t = _ready(make_user, api)
    cid = api(t).post("/api/orders/preview").json()["confirmation_id"]
    advance_time(11 * 60)  # TTL is 10 minutes
    assert _code(api(t).post("/api/orders", json={"confirmation_id": cid})) == "CONFIRMATION_EXPIRED"


def test_cart_change_after_preview_invalidates_id(make_user, api):
    t = _ready(make_user, api)
    cid = api(t).post("/api/orders/preview").json()["confirmation_id"]
    api(t).patch("/api/cart/items/D0005", json={"quantity": 3})
    assert _code(api(t).post("/api/orders", json={"confirmation_id": cid})) == "CART_CHANGED"


def test_newer_preview_supersedes_older(make_user, api):
    t = _ready(make_user, api)
    old = api(t).post("/api/orders/preview").json()["confirmation_id"]
    new = api(t).post("/api/orders/preview").json()["confirmation_id"]
    assert _code(api(t).post("/api/orders", json={"confirmation_id": old})) == "CONFIRMATION_SUPERSEDED"
    assert api(t).post("/api/orders", json={"confirmation_id": new}).status_code == 200


def test_empty_cart_cannot_be_previewed(make_user, api):
    t = make_user()
    assert _code(api(t).post("/api/orders/preview")) == "CART_EMPTY"


# ---------------------------------------------------------------- high value ----
def test_high_value_requires_separate_confirmation(make_user, api):
    t = _ready(make_user, api, qty=8)  # 8 x 286 = 2288 > 2000
    p = api(t).post("/api/orders/preview").json()
    assert p["requires_high_value_confirmation"] is True and p["total"] == 2288
    cid = p["confirmation_id"]
    # a single "yes" (= place_order straight away) is not enough
    assert _code(api(t).post("/api/orders", json={"confirmation_id": cid})) == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    # the ack must name the exact amount
    bad = api(t).post("/api/orders/confirm-high-value", json={"confirmation_id": cid, "acknowledged_total": 2000})
    assert _code(bad) == "HIGH_VALUE_TOTAL_MISMATCH"
    ok = api(t).post("/api/orders/confirm-high-value", json={"confirmation_id": cid, "acknowledged_total": 2288})
    assert ok.status_code == 200 and ok.json()["confirmed"] is True
    placed = api(t).post("/api/orders", json={"confirmation_id": cid})
    assert placed.status_code == 200 and placed.json()["total"] == 2288


def test_high_value_ack_does_not_survive_cart_change(make_user, api):
    t = _ready(make_user, api, qty=8)
    cid = api(t).post("/api/orders/preview").json()["confirmation_id"]
    api(t).post("/api/orders/confirm-high-value", json={"confirmation_id": cid, "acknowledged_total": 2288})
    api(t).patch("/api/cart/items/D0005", json={"quantity": 9})
    assert _code(api(t).post("/api/orders", json={"confirmation_id": cid})) == "CART_CHANGED"


def test_low_value_order_needs_no_ack(make_user, api):
    t = _ready(make_user, api, qty=6)  # 1716
    p = api(t).post("/api/orders/preview").json()
    assert p["requires_high_value_confirmation"] is False
    assert api(t).post("/api/orders", json={"confirmation_id": p["confirmation_id"]}).status_code == 200


# ------------------------------------------------------------- lifecycle ----
def test_lifecycle_and_cancel(make_user, api, advance_time):
    t = _ready(make_user, api)
    cid = api(t).post("/api/orders/preview").json()["confirmation_id"]
    order = api(t).post("/api/orders", json={"confirmation_id": cid}).json()
    oid = order["order_id"]
    seen = [order["status"]]
    for _ in range(200):  # SIM_SECONDS_PER_MINUTE=60 in tests: advance one simulated minute per step
        advance_time(60)
        st = api(t).get(f"/api/orders/{oid}").json()["status"]
        if st != seen[-1]:
            seen.append(st)
        if st == "DELIVERED":
            break
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    r = api(t).post(f"/api/orders/{oid}/cancel")
    assert _code(r) == "ORDER_NOT_CANCELLABLE"


def test_cancel_before_delivery(make_user, api):
    t = _ready(make_user, api)
    cid = api(t).post("/api/orders/preview").json()["confirmation_id"]
    oid = api(t).post("/api/orders", json={"confirmation_id": cid}).json()["order_id"]
    r = api(t).post(f"/api/orders/{oid}/cancel", json={"reason": "changed my mind"})
    assert r.status_code == 200 and r.json()["order"]["status"] == "CANCELLED"
    assert _code(api(t).post(f"/api/orders/{oid}/cancel")) == "ORDER_NOT_CANCELLABLE"
