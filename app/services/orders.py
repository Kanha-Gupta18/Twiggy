"""Preview -> (high-value ack) -> place, plus tracking and cancellation.

Confirmation-id design (PRD 7.6):
  * preview_order validates the cart and stores an OrderConfirmation row: random id, owner,
    SHA-256 fingerprint of the exact cart lines + prices, total, expiry (TTL), status ACTIVE.
    Any older ACTIVE confirmation for the user is SUPERSEDED.
  * place_order checks, in this order: id given -> exists AND belongs to caller -> not superseded
    -> not used -> not expired -> current cart fingerprint == pinned fingerprint -> restaurant open
    and every item still passes allergen/diet -> high-value ack present when total > threshold.
  * Consumption is a conditional UPDATE ... WHERE status='ACTIVE'; only one caller can win, and
    orders.confirmation_id is UNIQUE as a second, database-level backstop.
There is no other code path that creates an Order.
"""
from __future__ import annotations

import hashlib
import json
import math
import secrets
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app import clock
from app.config import settings
from app.models import CartItem, Order, OrderConfirmation, OrderItem, User
from app.schemas import CartLine, CancelResult, HighValueAck, OrderList, OrderOut, OrderPreview, TimelineStep
from app.services import geo
from app.services.cart import assert_cart_orderable, cart_items, compute_cart
from app.services.errors import CommerceError, GuardrailViolation, NotFound

LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
TERMINAL = {"DELIVERED", "CANCELLED"}


# ------------------------------------------------------------- helpers ----
def cart_fingerprint(user_id: int, items: list[CartItem]) -> str:
    payload = sorted((i.dish_id, i.quantity, i.dish.price) for i in items)
    return hashlib.sha256(json.dumps([user_id, payload]).encode()).hexdigest()


def _delivery_address(user: User) -> str:
    return user.address or f"{user.name or 'Customer'}, {user.city} (city centre)"


def _get_confirmation(db: Session, user: User, confirmation_id: str | None) -> OrderConfirmation:
    if not confirmation_id or not confirmation_id.strip():
        raise GuardrailViolation(
            "CONFIRMATION_REQUIRED",
            "place_order needs a confirmation_id from preview_order. Call preview_order, show the preview to the user "
            "and wait for their explicit 'yes'.",
        )
    conf = db.get(OrderConfirmation, confirmation_id.strip())
    if conf is None or conf.user_id != user.id:  # same error for 'missing' and 'not yours': no leakage
        raise GuardrailViolation("CONFIRMATION_NOT_FOUND", "Unknown confirmation_id. Call preview_order again.")
    if conf.status == "SUPERSEDED":
        raise GuardrailViolation("CONFIRMATION_SUPERSEDED", "A newer preview replaced this one. Use the latest confirmation_id.")
    if conf.status == "USED":
        raise GuardrailViolation("CONFIRMATION_ALREADY_USED", "This confirmation_id was already used to place an order.")
    if clock.as_utc(conf.expires_at) <= clock.now():
        raise GuardrailViolation("CONFIRMATION_EXPIRED", "This confirmation_id has expired. Call preview_order again.")
    return conf


def _assert_cart_matches(db: Session, user: User, conf: OrderConfirmation) -> list[CartItem]:
    items = cart_items(db, user)
    if not items or cart_fingerprint(user.id, items) != conf.cart_fingerprint:
        raise GuardrailViolation(
            "CART_CHANGED", "The cart changed after this preview. Call preview_order again and re-confirm with the user."
        )
    return items


# ------------------------------------------------------------- preview ----
def preview_order(db: Session, user: User) -> OrderPreview:
    items = cart_items(db, user)
    assert_cart_orderable(db, user, items)
    cart = compute_cart(db, user, items)
    now = clock.now()

    db.execute(
        update(OrderConfirmation)
        .where(OrderConfirmation.user_id == user.id, OrderConfirmation.status == "ACTIVE")
        .values(status="SUPERSEDED")
    )
    requires_hv = cart.total > settings.HIGH_VALUE_THRESHOLD
    conf = OrderConfirmation(
        id="cnf_" + secrets.token_urlsafe(18),
        user_id=user.id,
        restaurant_id=cart.restaurant_id,
        cart_fingerprint=cart_fingerprint(user.id, items),
        items=[line.model_dump() for line in cart.items],
        subtotal=cart.subtotal, delivery_fee=cart.delivery_fee, total=cart.total, eta_minutes=cart.eta_minutes or 0,
        requires_high_value=requires_hv, status="ACTIVE", created_at=now,
        expires_at=now + timedelta(seconds=settings.CONFIRMATION_TTL_SECONDS),
    )
    db.add(conf)
    db.flush()

    if requires_hv:
        next_step = (
            f"Show this preview. The total ₹{cart.total} is above ₹{settings.HIGH_VALUE_THRESHOLD}, so TWO separate user "
            "confirmations are required: first the items, then (in a later message) the amount. Only after the second one "
            "call confirm_high_value_order(confirmation_id, acknowledged_total) and then place_order."
        )
    else:
        next_step = "Show this preview to the user and ask them to confirm. Call place_order only after an explicit 'yes'."
    return OrderPreview(
        confirmation_id=conf.id, expires_at=conf.expires_at.isoformat(), expires_in_seconds=settings.CONFIRMATION_TTL_SECONDS,
        restaurant_id=cart.restaurant_id, restaurant_name=cart.restaurant_name, items=cart.items,
        subtotal=cart.subtotal, delivery_fee=cart.delivery_fee, total=cart.total, eta_minutes=cart.eta_minutes or 0,
        delivery_address=_delivery_address(user), requires_high_value_confirmation=requires_hv,
        high_value_threshold=settings.HIGH_VALUE_THRESHOLD, default_budget=user.default_budget,
        over_default_budget=cart.over_default_budget, next_step=next_step,
    )


# ----------------------------------------------------- high-value ack ----
def confirm_high_value_order(db: Session, user: User, confirmation_id: str, acknowledged_total: int) -> HighValueAck:
    conf = _get_confirmation(db, user, confirmation_id)
    _assert_cart_matches(db, user, conf)
    if not conf.requires_high_value:
        return HighValueAck(confirmation_id=conf.id, total=conf.total, confirmed=True,
                            next_step="Not a high-value order; no extra confirmation needed.")
    if int(acknowledged_total) != conf.total:
        raise GuardrailViolation(
            "HIGH_VALUE_TOTAL_MISMATCH",
            f"acknowledged_total ₹{acknowledged_total} does not match the order total ₹{conf.total}. "
            "Tell the user the exact amount and get their explicit confirmation.",
            expected_total=conf.total,
        )
    conf.high_value_confirmed_at = clock.now()
    db.flush()
    return HighValueAck(confirmation_id=conf.id, total=conf.total, confirmed=True,
                        next_step="High-value amount confirmed. You may now call place_order with this confirmation_id.")


# --------------------------------------------------------------- place ----
def place_order(db: Session, user: User, confirmation_id: str | None) -> OrderOut:
    conf = _get_confirmation(db, user, confirmation_id)
    items = _assert_cart_matches(db, user, conf)
    assert_cart_orderable(db, user, items)  # re-verify is_open, allergens, diet at the moment of placing
    if conf.requires_high_value and conf.high_value_confirmed_at is None:
        raise GuardrailViolation(
            "HIGH_VALUE_CONFIRMATION_REQUIRED",
            f"Order total ₹{conf.total} exceeds ₹{settings.HIGH_VALUE_THRESHOLD}. Ask the user to separately confirm this "
            "amount in a NEW message, then call confirm_high_value_order(confirmation_id, acknowledged_total) before place_order.",
            total=conf.total,
        )

    now = clock.now()
    won = db.execute(
        update(OrderConfirmation)
        .where(OrderConfirmation.id == conf.id, OrderConfirmation.user_id == user.id, OrderConfirmation.status == "ACTIVE")
        .values(status="USED", used_at=now)
        .execution_options(synchronize_session=False)
    ).rowcount
    if won != 1:
        raise GuardrailViolation("CONFIRMATION_ALREADY_USED", "This confirmation_id was already used to place an order.")

    restaurant = items[0].dish.restaurant
    dist = geo.haversine_km(geo.user_coords(user.city, user.lat, user.lng), (restaurant.lat, restaurant.lng))
    prep = max(i.dish.prep_minutes for i in items)
    travel = geo.travel_minutes(dist)
    order = Order(
        id="ORD-" + secrets.token_hex(4).upper(), user_id=user.id, restaurant_id=restaurant.id, confirmation_id=conf.id,
        subtotal=conf.subtotal, delivery_fee=conf.delivery_fee, total=conf.total,
        prep_minutes=prep, travel_minutes=travel, eta_minutes=2 + prep + travel,
        delivery_address=_delivery_address(user), placed_at=now,
        items=[OrderItem(dish_id=i.dish.id, name=i.dish.name, unit_price=i.dish.price, quantity=i.quantity) for i in items],
    )
    db.add(order)
    for i in items:
        db.delete(i)
    db.flush()
    return order_out(order)


# ----------------------------------------------------------- lifecycle ----
def _milestones(order: Order) -> dict[str, float]:
    """Simulated minutes after placement at which each status is reached."""
    return {
        "PLACED": 0,
        "ACCEPTED": 1,
        "PREPARING": 2,
        "OUT_FOR_DELIVERY": 2 + order.prep_minutes,
        "DELIVERED": 2 + order.prep_minutes + order.travel_minutes,
    }


def compute_status(order: Order) -> tuple[str, float]:
    """Time-based state machine: status is derived from placed_at, so no background worker is
    needed and every replica agrees. Returns (status, simulated minutes elapsed)."""
    placed = clock.as_utc(order.placed_at)
    if order.cancelled_at is not None:
        cancelled = clock.as_utc(order.cancelled_at)
        return "CANCELLED", (cancelled - placed).total_seconds() / settings.SIM_SECONDS_PER_MINUTE
    elapsed = (clock.now() - placed).total_seconds() / max(settings.SIM_SECONDS_PER_MINUTE, 0.001)
    status = "PLACED"
    for name, at in _milestones(order).items():
        if elapsed >= at:
            status = name
    return status, elapsed


def order_out(order: Order) -> OrderOut:
    status, elapsed = compute_status(order)
    placed = clock.as_utc(order.placed_at)
    timeline = []
    for name, at in _milestones(order).items():
        real_at = placed + timedelta(seconds=at * settings.SIM_SECONDS_PER_MINUTE)
        reached = status != "CANCELLED" and elapsed >= at
        if status == "CANCELLED":
            reached = elapsed >= at
        timeline.append(TimelineStep(status=name, at=real_at.isoformat(), reached=reached))
    if status == "CANCELLED":
        timeline.append(TimelineStep(status="CANCELLED", at=clock.as_utc(order.cancelled_at).isoformat(), reached=True))
    remaining = 0 if status in TERMINAL else max(0, math.ceil(order.eta_minutes - elapsed))
    return OrderOut(
        order_id=order.id, status=status, restaurant_id=order.restaurant_id, restaurant_name=order.restaurant.name,
        items=[CartLine(dish_id=i.dish_id, name=i.name, unit_price=i.unit_price, quantity=i.quantity,
                        line_total=i.unit_price * i.quantity, veg_type="", spice_level=0, allergens=[]) for i in order.items],
        subtotal=order.subtotal, delivery_fee=order.delivery_fee, total=order.total, eta_minutes=order.eta_minutes,
        minutes_remaining=remaining, placed_at=placed.isoformat(), delivery_address=order.delivery_address,
        timeline=timeline, cancellable=status not in TERMINAL, cancel_reason=order.cancel_reason,
    )


def _get_order(db: Session, user: User, order_id: str | None) -> Order:
    stmt = select(Order).where(Order.user_id == user.id).options(selectinload(Order.items), selectinload(Order.restaurant))
    if order_id:
        order = db.scalar(stmt.where(Order.id == order_id.strip().upper()))
    else:
        order = db.scalar(stmt.order_by(Order.placed_at.desc()).limit(1))
    if order is None:  # also returned for other users' orders: no cross-user leakage
        raise NotFound("ORDER_NOT_FOUND", "No such order for this user." if order_id else "You have no orders yet.")
    return order


def track_order(db: Session, user: User, order_id: str | None = None) -> OrderOut:
    return order_out(_get_order(db, user, order_id))


def list_orders(db: Session, user: User, limit: int = 10) -> OrderList:
    stmt = (
        select(Order).where(Order.user_id == user.id)
        .options(selectinload(Order.items), selectinload(Order.restaurant))
        .order_by(Order.placed_at.desc()).limit(max(1, min(limit, 50)))
    )
    orders = [order_out(o) for o in db.scalars(stmt).all()]
    return OrderList(orders=orders, count=len(orders))


def cancel_order(db: Session, user: User, order_id: str, reason: str | None = None) -> CancelResult:
    order = _get_order(db, user, order_id)
    status, _ = compute_status(order)
    if status in TERMINAL:
        raise CommerceError("ORDER_NOT_CANCELLABLE", f"Order {order.id} is already {status} and cannot be cancelled.", status=status)
    order.cancelled_at = clock.now()
    order.cancel_reason = (reason or "Cancelled by customer")[:300]
    db.flush()
    return CancelResult(order=order_out(order), message=f"Order {order.id} cancelled (was {status}).")
