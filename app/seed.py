"""Load the official dataset into the DB. Idempotent: only seeds when tables are empty.

Run manually with:  python -m app.seed
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import func, select

from app.config import DATA_DIR
from app.db import init_db, session_scope
from app.models import Dish, Restaurant

log = logging.getLogger(__name__)


def seed_if_empty() -> None:
    with session_scope() as db:
        if db.scalar(select(func.count()).select_from(Restaurant)):
            return
        restaurants = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
        dishes = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
        for r in restaurants:
            db.add(Restaurant(
                id=r["id"], name=r["name"], city=r["city"], cuisine=r["cuisine"],
                description=r.get("description", ""), lat=float(r["lat"]), lng=float(r["lng"]),
                rating=float(r["rating"]), open_hours=r["open_hours"], is_open=bool(r["is_open"]),
                price_band=int(r["price_band"]),
            ))
        db.flush()
        for d in dishes:
            db.add(Dish(
                id=d["id"], restaurant_id=d["restaurant_id"], name=d["name"], veg_type=d["veg_type"],
                jain_friendly=bool(d["jain_friendly"]), spice_level=int(d["spice_level"]),
                allergens=[str(a).strip().lower() for a in d.get("allergens", []) if str(a).strip()],
                price=int(d["price"]), prep_minutes=int(d["prep_minutes"]), rating=float(d["rating"]),
            ))
        log.info("Seeded %d restaurants and %d dishes", len(restaurants), len(dishes))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init_db()
    seed_if_empty()
    print("Seed complete.")
