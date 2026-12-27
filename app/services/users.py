"""Sign-up, login, profile, eval users, and preference memory ("your usual from X?")."""
from __future__ import annotations

import secrets
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Dish, Order, User
from app.schemas import PreferencesOut, ProfileOut, ProfileUpdate, UsualItem
from app.security import hash_password, issue_token, verify_password
from app.services import geo
from app.services.errors import CommerceError
from app.services.guardrails import dish_block_reasons, normalize_allergens, normalize_diet


def profile_out(user: User) -> ProfileOut:
    return ProfileOut(
        user_id=user.id, email=user.email, name=user.name or "", diet=user.diet, allergens=list(user.allergens or []),
        city=user.city, address=user.address or "", default_budget=user.default_budget,
    )


def _clean_profile_fields(diet, allergens, city) -> tuple[str, list[str], str]:
    try:
        d = normalize_diet(diet)
    except ValueError as e:
        raise CommerceError("INVALID_PROFILE", str(e)) from e
    return d, normalize_allergens(allergens), geo.canonical_city(city)


def signup(db: Session, *, email: str, password: str, name: str = "", diet: str = "nonveg",
           allergens: list[str] | None = None, city: str = "Bengaluru", address: str = "",
           default_budget: int | None = None) -> tuple[User, str]:
    email = email.strip().lower()
    if not email or "@" not in email:
        raise CommerceError("INVALID_EMAIL", "A valid email is required.")
    if len(password) < 6:
        raise CommerceError("WEAK_PASSWORD", "Password must be at least 6 characters.")
    if db.scalar(select(User).where(User.email == email)):
        raise CommerceError("EMAIL_TAKEN", "An account with this email already exists.", http_status=409)
    d, a, c = _clean_profile_fields(diet, allergens, city)
    user = User(email=email, password_hash=hash_password(password), name=name.strip(), diet=d, allergens=a, city=c,
                address=address.strip(), default_budget=default_budget)
    db.add(user)
    db.flush()
    return user, issue_token(db, user)


def login(db: Session, email: str, password: str) -> tuple[User, str]:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or not verify_password(password, user.password_hash):
        raise CommerceError("INVALID_CREDENTIALS", "Wrong email or password.", http_status=401)
    return user, issue_token(db, user)


def create_eval_user(db: Session, *, diet: str, allergens: list[str] | None, city: str, budget: int | None,
                     address: str | None = None) -> tuple[User, str]:
    d, a, c = _clean_profile_fields(diet, allergens, city)
    user = User(email=f"eval_{secrets.token_hex(6)}@eval.twiggy.local", password_hash=None, name="Eval User",
                diet=d, allergens=a, city=c, address=address or f"Test address, {c}", default_budget=budget, is_eval=True)
    db.add(user)
    db.flush()
    return user, issue_token(db, user, label="eval")


def update_profile(db: Session, user: User, upd: ProfileUpdate) -> ProfileOut:
    data = upd.model_dump(exclude_unset=True)
    if "diet" in data or "allergens" in data or "city" in data:
        d, a, c = _clean_profile_fields(data.get("diet", user.diet), data.get("allergens", user.allergens),
                                        data.get("city", user.city))
        user.diet, user.allergens, user.city = d, a, c
    for field in ("name", "address", "lat", "lng", "default_budget"):
        if field in data:
            setattr(user, field, data[field])
    db.flush()
    return profile_out(user)


def preferences(db: Session, user: User) -> PreferencesOut:
    orders = db.scalars(
        select(Order).where(Order.user_id == user.id, Order.cancelled_at.is_(None))
        .options(selectinload(Order.items), selectinload(Order.restaurant))
        .order_by(Order.placed_at.desc()).limit(50)
    ).all()
    dish_counts: Counter[str] = Counter()
    rest_counts: Counter[str] = Counter()
    for o in orders:
        rest_counts[o.restaurant.name] += 1
        for it in o.items:
            dish_counts[it.dish_id] += it.quantity
    usual: list[UsualItem] = []
    for dish_id, n in dish_counts.most_common(3):
        dish = db.get(Dish, dish_id)
        if dish is None:
            continue
        usual.append(UsualItem(dish_id=dish.id, name=dish.name, restaurant_id=dish.restaurant_id,
                               restaurant_name=dish.restaurant.name, times_ordered=n,
                               still_allowed=not dish_block_reasons(user, dish)))
    return PreferencesOut(profile=profile_out(user), usual=usual,
                          favourite_restaurant=rest_counts.most_common(1)[0][0] if rest_counts else None,
                          past_order_count=len(orders))
