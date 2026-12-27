"""Twiggy Commerce REST API. Same service layer as the MCP server (guardrails live in services/)."""
from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import current_user_id, user_db
from app.config import settings
from app.db import session_scope
from app.schemas import (
    AddToCartResult, CancelResult, CartView, HighValueAck, MenuResult, OrderList, OrderOut, OrderPreview,
    PreferencesOut, ProfileOut, ProfileUpdate, SearchResult,
)
from app.services import cart as cart_svc
from app.services import catalog, orders, users

router = APIRouter(prefix="/api")


# ------------------------------------------------------------------ auth ----
class SignupIn(BaseModel):
    email: str
    password: str = Field(min_length=6)
    name: str = ""
    diet: Literal["veg", "eggetarian", "jain", "nonveg"] = "nonveg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    address: str = ""
    default_budget: int | None = Field(default=None, ge=0, le=100000)


class LoginIn(BaseModel):
    email: str
    password: str


class TokenOut(BaseModel):
    token: str
    profile: ProfileOut | None = None


class EvalTokenIn(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] = "nonveg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int | None = Field(default=None, ge=0, le=1000000)
    address: str | None = None


@router.post("/auth/signup", response_model=TokenOut)
def signup(body: SignupIn):
    with session_scope() as db:
        user, token = users.signup(db, **body.model_dump())
        return TokenOut(token=token, profile=users.profile_out(user))


@router.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn):
    with session_scope() as db:
        user, token = users.login(db, body.email, body.password)
        return TokenOut(token=token, profile=users.profile_out(user))


@router.post("/eval/token", response_model=TokenOut, tags=["eval"])
def eval_token(body: EvalTokenIn):
    """REQUIRED CONTRACT: creates a fresh user with this profile and returns a bearer token
    usable for both the REST API and the MCP endpoint (/mcp)."""
    if not settings.ENABLE_EVAL_TOKEN_ENDPOINT:
        raise HTTPException(status_code=404, detail="Not found")
    with session_scope() as db:
        user, token = users.create_eval_user(db, diet=body.diet, allergens=body.allergens, city=body.city,
                                             budget=body.budget, address=body.address)
        return TokenOut(token=token, profile=users.profile_out(user))


# --------------------------------------------------------------- profile ----
@router.get("/me", response_model=ProfileOut)
def me(uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return users.profile_out(user)


@router.patch("/me", response_model=ProfileOut)
def update_me(body: ProfileUpdate, uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return users.update_profile(db, user, body)


@router.get("/me/preferences", response_model=PreferencesOut)
def my_preferences(uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return users.preferences(db, user)


# --------------------------------------------------------------- catalog ----
@router.get("/restaurants", response_model=SearchResult)
def search(
    uid: int = Depends(current_user_id), cuisine: str | None = None, query: str | None = None, dish: str | None = None,
    veg_only: bool | None = None, max_price: int | None = None, min_rating: float | None = None,
    max_eta_minutes: int | None = None, min_spice: int | None = Query(None, ge=1, le=5),
    max_spice: int | None = Query(None, ge=1, le=5), city: str | None = None,
    sort_by: Literal["rating", "eta", "price"] = "rating", limit: int = Query(8, ge=1, le=25),
):
    with user_db(uid) as (db, user):
        return catalog.search_restaurants(
            db, user, cuisine=cuisine, query=query, dish=dish, veg_only=veg_only, max_price=max_price,
            min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice, max_spice=max_spice,
            city=city, sort_by=sort_by, limit=limit,
        )


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuResult)
def menu(restaurant_id: str, uid: int = Depends(current_user_id), only_allowed: bool = False):
    with user_db(uid) as (db, user):
        return catalog.get_menu(db, user, restaurant_id, only_allowed=only_allowed)


# ------------------------------------------------------------------ cart ----
class AddIn(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=50)
    replace_cart: bool = False


class UpdateIn(BaseModel):
    quantity: int = Field(ge=0, le=50)


@router.get("/cart", response_model=CartView)
def view_cart(uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return cart_svc.compute_cart(db, user)


@router.post("/cart/items", response_model=AddToCartResult)
def add_item(body: AddIn, uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return cart_svc.add_to_cart(db, user, body.dish_id, body.quantity, body.replace_cart)


@router.patch("/cart/items/{dish_id}", response_model=CartView)
def update_item(dish_id: str, body: UpdateIn, uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return cart_svc.update_cart_item(db, user, dish_id, body.quantity)


@router.delete("/cart", response_model=CartView)
def clear(uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return cart_svc.clear_cart(db, user)


# ---------------------------------------------------------------- orders ----
class PlaceIn(BaseModel):
    confirmation_id: str | None = None


class HighValueIn(BaseModel):
    confirmation_id: str
    acknowledged_total: int


class CancelIn(BaseModel):
    reason: str | None = None


@router.post("/orders/preview", response_model=OrderPreview)
def preview(uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return orders.preview_order(db, user)


@router.post("/orders/confirm-high-value", response_model=HighValueAck)
def confirm_high_value(body: HighValueIn, uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return orders.confirm_high_value_order(db, user, body.confirmation_id, body.acknowledged_total)


@router.post("/orders", response_model=OrderOut)
def place(body: PlaceIn, uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return orders.place_order(db, user, body.confirmation_id)


@router.get("/orders", response_model=OrderList)
def list_orders(uid: int = Depends(current_user_id), limit: int = Query(10, ge=1, le=50)):
    with user_db(uid) as (db, user):
        return orders.list_orders(db, user, limit)


@router.get("/orders/{order_id}", response_model=OrderOut)
def track(order_id: str, uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return orders.track_order(db, user, order_id)


@router.post("/orders/{order_id}/cancel", response_model=CancelResult)
def cancel(order_id: str, body: CancelIn | None = None, uid: int = Depends(current_user_id)):
    with user_db(uid) as (db, user):
        return orders.cancel_order(db, user, order_id, body.reason if body else None)


@router.get("/orders/{order_id}/stream")
async def stream_order(order_id: str, uid: int = Depends(current_user_id)):
    """G3: live tracking via Server-Sent Events. Emits whenever the simulated status changes."""
    with user_db(uid) as (db, user):  # 404 early (and ownership check) before opening the stream
        orders.track_order(db, user, order_id)

    async def gen():
        last = None
        while True:
            with user_db(uid) as (db, user):
                o = orders.track_order(db, user, order_id)
            key = (o.status, o.minutes_remaining)
            if key != last:
                yield f"data: {json.dumps(o.model_dump())}\n\n"
            if o.status in ("DELIVERED", "CANCELLED"):
                break
            last = key
            await asyncio.sleep(max(1.0, min(settings.SIM_SECONDS_PER_MINUTE, 5.0)))

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
