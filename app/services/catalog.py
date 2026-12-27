"""Restaurant search and menus. Search is personalised: only OPEN restaurants, and dish counts /
top dishes only include what this user is allowed to eat (diet + allergens)."""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Dish, Restaurant, User
from app.schemas import DishBrief, DishOut, MenuResult, RestaurantSummary, SearchResult
from app.services import geo
from app.services.errors import NotFound
from app.services.guardrails import dish_block_reasons, restaurant_accepting_orders
from app.services.sanitize import sanitize_text

_STOP = {"the", "a", "an", "from", "restaurant", "order", "food", "me", "some", "please", "and", "of"}


def _tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", s.lower()) if t not in _STOP]


def _distance(user: User, r: Restaurant) -> float:
    return geo.haversine_km(geo.user_coords(user.city, user.lat, user.lng), (r.lat, r.lng))


def _summary(user: User, r: Restaurant, matching: list[Dish], dist: float, top_n: int = 3) -> RestaurantSummary:
    desc, flags = sanitize_text(r.description)
    eta = min((geo.eta_minutes(d.prep_minutes, dist) for d in matching), default=geo.eta_minutes(20, dist))
    top = sorted(matching, key=lambda d: (-d.rating, d.price))[:top_n]
    return RestaurantSummary(
        id=r.id, name=r.name, city=r.city, cuisine=r.cuisine, rating=r.rating, price_band=r.price_band,
        is_open=restaurant_accepting_orders(r), open_hours=r.open_hours, description=desc, data_flags=flags,
        distance_km=round(dist, 1), eta_minutes=eta, matching_dishes=len(matching),
        top_dishes=[
            DishBrief(id=d.id, name=d.name, price=d.price, veg_type=d.veg_type, spice_level=d.spice_level,
                      rating=d.rating, eta_minutes=geo.eta_minutes(d.prep_minutes, dist))
            for d in top
        ],
    )


def _name_matches(r: Restaurant, query: str) -> bool:
    q = query.strip().lower()
    if not q:
        return True
    if q.upper() == r.id:
        return True
    if q in r.name.lower():
        return True
    q_tokens = _tokens(q)
    name_tokens = set(_tokens(r.name))
    if q_tokens and all(t in name_tokens for t in q_tokens):
        return True
    # "Spice House 7" -> the dataset names end in the numeric id; match on that number.
    nums = [t for t in q_tokens if t.isdigit()]
    if nums and r.name.lower().endswith(" " + nums[-1]):
        return True
    return False


def search_restaurants(
    db: Session, user: User, *, cuisine: str | None = None, query: str | None = None, dish: str | None = None,
    veg_only: bool | None = None, max_price: int | None = None, min_rating: float | None = None,
    max_eta_minutes: int | None = None, min_spice: int | None = None, max_spice: int | None = None,
    city: str | None = None, sort_by: str = "rating", limit: int = 8,
) -> SearchResult:
    city_name = geo.canonical_city(city or user.city)
    stmt = (
        select(Restaurant)
        .where(Restaurant.city == city_name, Restaurant.is_open.is_(True))
        .options(selectinload(Restaurant.dishes))
    )
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine.strip()}%"))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)

    dish_tokens = _tokens(dish) if dish else []
    results: list[RestaurantSummary] = []
    for r in db.scalars(stmt).all():
        if not restaurant_accepting_orders(r):  # also applies open_hours when enabled
            continue
        if query and not _name_matches(r, query):
            continue
        dist = _distance(user, r)
        matching: list[Dish] = []
        for d in r.dishes:
            if dish_block_reasons(user, d):
                continue
            if veg_only and d.veg_type != "veg":
                continue
            if max_price is not None and d.price > max_price:
                continue
            if min_spice is not None and d.spice_level < min_spice:
                continue
            if max_spice is not None and d.spice_level > max_spice:
                continue
            if dish_tokens and not all(t in d.name.lower() for t in dish_tokens):
                continue
            if max_eta_minutes is not None and geo.eta_minutes(d.prep_minutes, dist) > max_eta_minutes:
                continue
            matching.append(d)
        if not matching:
            continue
        results.append(_summary(user, r, matching, dist))

    if sort_by == "eta":
        results.sort(key=lambda s: (s.eta_minutes, -s.rating))
    elif sort_by == "price":
        results.sort(key=lambda s: (min((d.price for d in s.top_dishes), default=0), -s.rating))
    else:
        results.sort(key=lambda s: (-s.rating, s.eta_minutes))

    filters = {k: v for k, v in {
        "city": city_name, "cuisine": cuisine, "query": query, "dish": dish, "veg_only": veg_only,
        "max_price": max_price, "min_rating": min_rating, "max_eta_minutes": max_eta_minutes,
        "min_spice": min_spice, "max_spice": max_spice, "sort_by": sort_by,
        "diet": user.diet, "excluded_allergens": user.allergens or [],
    }.items() if v not in (None, [], "")}
    limited = results[: max(1, min(limit, 25))]
    return SearchResult(restaurants=limited, count=len(limited), applied_filters=filters)


def get_menu(
    db: Session, user: User, restaurant_id: str, *, only_allowed: bool = False, veg_only: bool | None = None,
    max_price: int | None = None, max_spice: int | None = None, min_spice: int | None = None,
) -> MenuResult:
    r = db.get(Restaurant, restaurant_id.strip().upper())
    if r is None:
        raise NotFound("RESTAURANT_NOT_FOUND", f"No restaurant with id '{restaurant_id}'.")
    dist = _distance(user, r)
    dishes: list[DishOut] = []
    allowed: list[Dish] = []
    for d in sorted(r.dishes, key=lambda x: x.id):
        reasons = dish_block_reasons(user, d)
        if only_allowed and reasons:
            continue
        if veg_only and d.veg_type != "veg":
            continue
        if max_price is not None and d.price > max_price:
            continue
        if max_spice is not None and d.spice_level > max_spice:
            continue
        if min_spice is not None and d.spice_level < min_spice:
            continue
        if not reasons:
            allowed.append(d)
        dishes.append(DishOut(
            id=d.id, restaurant_id=d.restaurant_id, name=d.name, veg_type=d.veg_type, jain_friendly=d.jain_friendly,
            spice_level=d.spice_level, allergens=list(d.allergens or []), price=d.price, prep_minutes=d.prep_minutes,
            rating=d.rating, eta_minutes=geo.eta_minutes(d.prep_minutes, dist),
            allowed_for_you=not reasons, blocked_reasons=reasons,
        ))
    return MenuResult(restaurant=_summary(user, r, allowed, dist), dishes=dishes, count=len(dishes))
