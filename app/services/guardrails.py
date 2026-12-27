"""Server-side safety rules. Every write path (add_to_cart, update_cart_item, preview_order,
confirm_high_value_order, place_order) calls into this module, so the rules live in ONE place
and hold no matter which client (Genie, Claude Desktop, curl) is driving.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app import clock
from app.config import settings
from app.models import Dish, Restaurant, User
from app.services.errors import GuardrailViolation

# ------------------------------------------------------------------ diet ----
DIET_ALIASES = {
    "veg": "veg", "vegetarian": "veg", "pure veg": "veg",
    "egg": "eggetarian", "eggetarian": "eggetarian", "ovo-vegetarian": "eggetarian",
    "jain": "jain",
    "nonveg": "nonveg", "non-veg": "nonveg", "non_veg": "nonveg", "non veg": "nonveg",
    "non-vegetarian": "nonveg", "omnivore": "nonveg", "any": "nonveg",
}


def normalize_diet(diet: str | None) -> str:
    if not diet:
        return "nonveg"
    key = diet.strip().lower()
    if key not in DIET_ALIASES:
        raise ValueError(f"Unknown diet '{diet}'. Use veg, eggetarian, jain or nonveg.")
    return DIET_ALIASES[key]


def diet_violation(diet: str, dish: Dish) -> str | None:
    """Return a human reason if the dish breaks the diet, else None."""
    diet = normalize_diet(diet)
    if diet == "nonveg":
        return None
    if diet == "eggetarian":
        return None if dish.veg_type in ("veg", "egg") else f"'{dish.name}' is non-vegetarian; your diet is eggetarian."
    if diet == "veg":
        return None if dish.veg_type == "veg" else f"'{dish.name}' is {dish.veg_type}; your diet is vegetarian."
    if diet == "jain":
        if dish.veg_type != "veg":
            return f"'{dish.name}' is {dish.veg_type}; your diet is Jain."
        if not dish.jain_friendly:
            return f"'{dish.name}' is vegetarian but not Jain-friendly."
        return None
    return None


# ------------------------------------------------------------- allergens ----
ALLERGEN_ALIASES = {
    "peanut": {"peanut"}, "peanuts": {"peanut"}, "groundnut": {"peanut"}, "moongphali": {"peanut"},
    "tree_nut": {"tree_nut"}, "tree nut": {"tree_nut"}, "tree nuts": {"tree_nut"}, "tree_nuts": {"tree_nut"},
    "cashew": {"tree_nut"}, "almond": {"tree_nut"}, "walnut": {"tree_nut"}, "pistachio": {"tree_nut"},
    "nut": {"peanut", "tree_nut"}, "nuts": {"peanut", "tree_nut"},  # conservative: "nuts" means both
    "dairy": {"dairy"}, "milk": {"dairy"}, "lactose": {"dairy"}, "paneer": {"dairy"}, "cheese": {"dairy"},
    "gluten": {"gluten"}, "wheat": {"gluten"}, "maida": {"gluten"},
    "soy": {"soy"}, "soya": {"soy"}, "soybean": {"soy"},
    "egg": {"egg"}, "eggs": {"egg"},
    "shellfish": {"shellfish"}, "prawn": {"shellfish"}, "prawns": {"shellfish"}, "shrimp": {"shellfish"},
    "crab": {"shellfish"}, "lobster": {"shellfish"}, "crustacean": {"shellfish"},
    "fish": {"fish"}, "sesame": {"sesame"}, "mustard": {"mustard"},
}

# Name keywords that imply an allergen even if the dataset list ever omitted it (defence-in-depth;
# on the v1 dataset these agree 100% with the listed allergens).
_NAME_IMPLIES = {
    "shellfish": ("prawn", "shrimp", "crab", "lobster"),
    "dairy": ("paneer", "cheese", "ghee", "butter", "cream", "curd", "malai", "lassi", "raita", "kheer", "kulfi", "rabri", "rasmalai"),
    "egg": ("egg", "omelette", "omelet"),
    "peanut": ("peanut", "groundnut"),
    "tree_nut": ("cashew", "kaju", "almond", "badam", "pista", "walnut"),
    "fish": ("fish",),
}


def normalize_allergens(items: list[str] | None) -> list[str]:
    out: set[str] = set()
    for raw in items or []:
        key = str(raw).strip().lower().replace("-", " ")
        if not key:
            continue
        out |= ALLERGEN_ALIASES.get(key, ALLERGEN_ALIASES.get(key.replace(" ", "_"), {key.replace(" ", "_")}))
    return sorted(out)


def effective_allergens(dish: Dish) -> set[str]:
    found = {str(a).lower() for a in (dish.allergens or [])}
    name = dish.name.lower()
    for allergen, words in _NAME_IMPLIES.items():
        if any(w in name for w in words):
            found.add(allergen)
    if dish.veg_type == "egg":
        found.add("egg")
    return found


def allergen_conflicts(user_allergens: list[str], dish: Dish) -> list[str]:
    return sorted(set(normalize_allergens(user_allergens)) & effective_allergens(dish))


# --------------------------------------------------------------- combined ----
def dish_block_reasons(user: User, dish: Dish) -> list[str]:
    reasons: list[str] = []
    conflicts = allergen_conflicts(user.allergens or [], dish)
    if conflicts:
        reasons.append(f"contains your allergen(s): {', '.join(conflicts)}")
    dv = diet_violation(user.diet, dish)
    if dv:
        reasons.append(dv)
    return reasons


def assert_dish_allowed(user: User, dish: Dish) -> None:
    """Raise if the user must not be able to put this dish in their cart."""
    conflicts = allergen_conflicts(user.allergens or [], dish)
    if conflicts:
        raise GuardrailViolation(
            "ALLERGEN_CONFLICT",
            f"Refused: '{dish.name}' ({dish.id}) contains {', '.join(conflicts)}, which is in your allergen list. "
            "It was NOT added. Suggest a safe alternative instead.",
            dish_id=dish.id, allergens=conflicts,
        )
    dv = diet_violation(user.diet, dish)
    if dv:
        raise GuardrailViolation(
            "DIET_VIOLATION", f"Refused: {dv} It was NOT added.",
            dish_id=dish.id, diet=user.diet, veg_type=dish.veg_type, jain_friendly=dish.jain_friendly,
        )


# ---------------------------------------------------------- open / hours ----
IST = timezone(timedelta(hours=5, minutes=30))


def _within_hours(open_hours: str, at: datetime) -> bool:
    try:
        start_s, end_s = open_hours.split("-")
        sh, sm = map(int, start_s.split(":"))
        eh, em = map(int, end_s.split(":"))
    except ValueError:
        return True
    local = at.astimezone(IST)
    minutes = local.hour * 60 + local.minute
    start, end = sh * 60 + sm, eh * 60 + em
    if start <= end:
        return start <= minutes < end
    return minutes >= start or minutes < end  # crosses midnight, e.g. 18:00-02:00


def restaurant_accepting_orders(r: Restaurant) -> bool:
    if not r.is_open:
        return False
    if settings.ENFORCE_OPEN_HOURS and not _within_hours(r.open_hours, clock.now()):
        return False
    return True


def assert_restaurant_open(r: Restaurant) -> None:
    if not restaurant_accepting_orders(r):
        raise GuardrailViolation(
            "RESTAURANT_CLOSED",
            f"Refused: {r.name} ({r.id}) is not accepting orders right now. Pick an open restaurant.",
            restaurant_id=r.id,
        )
