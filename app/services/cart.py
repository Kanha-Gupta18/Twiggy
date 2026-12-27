"""Per-user cart. One restaurant per cart (as on every real delivery app). Every mutation
re-runs the guardrails; a refused dish is never written, not even temporarily."""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.models import CartItem, Dish, Restaurant, User
from app.schemas import AddToCartResult, CartLine, CartView
from app.services import geo
from app.services.errors import CommerceError, GuardrailViolation, NotFound
from app.services.guardrails import assert_dish_allowed, assert_restaurant_open, dish_block_reasons, restaurant_accepting_orders


def _line(item: CartItem) -> CartLine:
    d = item.dish
    return CartLine(
        dish_id=d.id, name=d.name, unit_price=d.price, quantity=item.quantity, line_total=d.price * item.quantity,
        veg_type=d.veg_type, spice_level=d.spice_level, allergens=list(d.allergens or []),
    )


def cart_items(db: Session, user: User) -> list[CartItem]:
    stmt = (
        select(CartItem)
        .where(CartItem.user_id == user.id)
        .options(selectinload(CartItem.dish).selectinload(Dish.restaurant))
        .order_by(CartItem.added_at, CartItem.id)
    )
    return list(db.scalars(stmt).all())


def compute_cart(db: Session, user: User, items: list[CartItem] | None = None) -> CartView:
    items = cart_items(db, user) if items is None else items
    if not items:
        return CartView(default_budget=user.default_budget)
    r: Restaurant = items[0].dish.restaurant
    lines = [_line(i) for i in items]
    subtotal = sum(line.line_total for line in lines)
    total = subtotal + settings.DELIVERY_FEE
    dist = geo.haversine_km(geo.user_coords(user.city, user.lat, user.lng), (r.lat, r.lng))
    eta = geo.eta_minutes(max(i.dish.prep_minutes for i in items), dist)
    warnings: list[str] = []
    if not restaurant_accepting_orders(r):
        warnings.append(f"{r.name} is closed now; this cart cannot be ordered.")
    for i in items:
        reasons = dish_block_reasons(user, i.dish)
        if reasons:  # possible only if the profile changed after the item was added
            warnings.append(f"{i.dish.name}: {'; '.join(reasons)}. Remove it before ordering.")
    over_budget = user.default_budget is not None and total > user.default_budget
    if over_budget:
        warnings.append(f"Total ₹{total} is above your default budget of ₹{user.default_budget}.")
    high_value = total > settings.HIGH_VALUE_THRESHOLD
    if high_value:
        warnings.append(f"Total ₹{total} exceeds ₹{settings.HIGH_VALUE_THRESHOLD}: a separate high-value confirmation will be required.")
    return CartView(
        restaurant_id=r.id, restaurant_name=r.name, items=lines, item_count=sum(i.quantity for i in items),
        subtotal=subtotal, delivery_fee=settings.DELIVERY_FEE, total=total, eta_minutes=eta,
        default_budget=user.default_budget, over_default_budget=over_budget, high_value=high_value, warnings=warnings,
    )


def _get_dish(db: Session, dish_id: str) -> Dish:
    dish = db.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise NotFound("DISH_NOT_FOUND", f"No dish with id '{dish_id}'.")
    return dish


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int = 1, replace_cart: bool = False) -> AddToCartResult:
    if quantity < 1:
        raise CommerceError("INVALID_QUANTITY", "Quantity must be at least 1. Use update_cart_item to reduce or remove.")
    dish = _get_dish(db, dish_id)
    # Guardrails first: nothing is written if any check fails.
    assert_restaurant_open(dish.restaurant)
    assert_dish_allowed(user, dish)

    items = cart_items(db, user)
    if items and items[0].dish.restaurant_id != dish.restaurant_id:
        if not replace_cart:
            raise CommerceError(
                "CART_RESTAURANT_CONFLICT",
                f"Your cart has items from {items[0].dish.restaurant.name}. A cart can hold one restaurant. "
                "Ask the user whether to start a new cart, then retry with replace_cart=true.",
                current_restaurant_id=items[0].dish.restaurant_id,
            )
        db.execute(delete(CartItem).where(CartItem.user_id == user.id))
        db.flush()
        items = []

    existing = next((i for i in items if i.dish_id == dish.id), None)
    new_qty = (existing.quantity if existing else 0) + quantity
    if new_qty > settings.MAX_QTY_PER_ITEM:
        raise CommerceError("INVALID_QUANTITY", f"Max {settings.MAX_QTY_PER_ITEM} of one dish per order.")
    if existing:
        existing.quantity = new_qty
        line_item = existing
    else:
        line_item = CartItem(user_id=user.id, dish_id=dish.id, quantity=quantity)
        db.add(line_item)
    db.flush()
    db.refresh(line_item)
    cart = compute_cart(db, user)
    return AddToCartResult(
        added=_line(line_item), cart=cart,
        message=f"Added {quantity} x {dish.name}. Cart total ₹{cart.total}.",
    )


def update_cart_item(db: Session, user: User, dish_id: str, quantity: int) -> CartView:
    if quantity < 0 or quantity > settings.MAX_QTY_PER_ITEM:
        raise CommerceError("INVALID_QUANTITY", f"Quantity must be 0..{settings.MAX_QTY_PER_ITEM} (0 removes the item).")
    dish = _get_dish(db, dish_id)
    item = db.scalar(select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish.id))
    if item is None:
        raise NotFound("NOT_IN_CART", f"'{dish.name}' ({dish.id}) is not in your cart.")
    if quantity == 0:
        db.delete(item)
    else:
        if quantity > item.quantity:  # increasing: re-check like a fresh add
            assert_restaurant_open(dish.restaurant)
            assert_dish_allowed(user, dish)
        item.quantity = quantity
    db.flush()
    return compute_cart(db, user)


def clear_cart(db: Session, user: User) -> CartView:
    db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    db.flush()
    return compute_cart(db, user, items=[])


def assert_cart_orderable(db: Session, user: User, items: list[CartItem]) -> None:
    """Full re-validation used by preview_order and place_order (state may have changed)."""
    if not items:
        raise CommerceError("CART_EMPTY", "Your cart is empty.")
    assert_restaurant_open(items[0].dish.restaurant)
    for i in items:
        assert_dish_allowed(user, i.dish)
    if len({i.dish.restaurant_id for i in items}) > 1:  # unreachable via add_to_cart, kept as invariant
        raise GuardrailViolation("CART_RESTAURANT_CONFLICT", "Cart contains items from several restaurants.")
