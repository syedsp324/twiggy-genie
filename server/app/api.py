"""REST API: auth, profile, and the commerce endpoints the Genie web app uses."""

from __future__ import annotations

import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import geo, kernel, security, service
from .kernel import Refusal
from .models import User

router = APIRouter(prefix="/api")


# ---------------------------------------------------------------- dependencies

def get_db(request: Request):
    with request.app.state.database.session() as db:
        yield db


Db = Annotated[Session, Depends(get_db)]


def bearer(request: Request) -> str | None:
    h = request.headers.get("authorization", "")
    parts = h.split()
    return parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else None


def current_user(request: Request, db: Db) -> User:
    raw = bearer(request)
    user = security.user_for_token(db, raw)
    if user is None:
        raise HTTPException(401, detail={"error": {"code": "UNAUTHORIZED", "message": "A valid bearer token is required."}},
                            headers={"WWW-Authenticate": 'Bearer realm="twiggy"'})
    request.state.raw_token = raw
    return user


Me = Annotated[User, Depends(current_user)]


# ---------------------------------------------------------------- rate limit (in memory, per IP)

_hits: dict[str, list[float]] = {}


def rate_limit(max_calls: int, per_seconds: int = 60):
    import time

    def dep(request: Request) -> None:
        ip = request.client.host if request.client else "unknown"
        key = f"{request.url.path}:{ip}"
        now = time.time()
        recent = [t for t in _hits.get(key, []) if now - t < per_seconds]
        if len(recent) >= max_calls:
            raise HTTPException(429, detail={"error": {"code": "RATE_LIMITED", "message": "Too many requests."}})
        recent.append(now)
        _hits[key] = recent

    return dep


# ---------------------------------------------------------------- profile models

def _diet(v: Any) -> str:
    d = kernel.parse_diet(v)
    if d is None:
        raise ValueError("diet must be veg, jain, eggetarian or nonveg")
    return d


def _allergens(v: Any) -> list[str]:
    if not isinstance(v, list):
        raise ValueError("allergens must be a list")
    return kernel.normalize_all([str(x) for x in v][:20])


class Signup(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    name: str = Field("", max_length=80)
    address: str = Field("", max_length=300)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    city: str = Field("", max_length=60)
    diet: str = "nonveg"
    allergens: list[str] = []
    budget: int = Field(500, ge=50, le=20000)

    _d = field_validator("diet", mode="before")(lambda cls, v: _diet(v))
    _a = field_validator("allergens", mode="before")(lambda cls, v: _allergens(v))


class Login(BaseModel):
    email: EmailStr
    password: str


class ProfilePatch(BaseModel):
    model_config = {"extra": "forbid"}
    name: str | None = Field(None, max_length=80)
    address: str | None = Field(None, max_length=300)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    city: str | None = Field(None, max_length=60)
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = Field(None, ge=50, le=20000)

    _d = field_validator("diet", mode="before")(lambda cls, v: None if v is None else _diet(v))
    _a = field_validator("allergens", mode="before")(lambda cls, v: None if v is None else _allergens(v))


class EvalToken(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str = Field("Bengaluru", max_length=60)
    budget: int = Field(500, ge=50, le=20000)

    _d = field_validator("diet", mode="before")(lambda cls, v: _diet(v))
    _a = field_validator("allergens", mode="before")(lambda cls, v: _allergens(v))


def public_user(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "address": u.address, "lat": u.lat, "lng": u.lng,
            "city": u.city, "diet": u.diet, "allergens": list(u.allergens or []), "budget": u.budget}


# ---------------------------------------------------------------- auth and profile

@router.post("/auth/signup", status_code=201, dependencies=[Depends(rate_limit(30))])
def signup(body: Signup, db: Db):
    email = body.email.lower()
    if db.execute(select(User).where(User.email == email)).scalar_one_or_none():
        raise HTTPException(409, detail={"error": {"code": "EMAIL_TAKEN", "message": "Email already registered."}})
    lat, lng = body.lat, body.lng
    if lat is None or lng is None:
        lat, lng = geo.city_centre(body.city or "Bengaluru")
    user = User(email=email, password_hash=security.hash_password(body.password), name=body.name,
                address=body.address, lat=lat, lng=lng, city=body.city, diet=body.diet,
                allergens=body.allergens, budget=body.budget)
    db.add(user)
    db.flush()
    return {"token": security.issue_token(db, user.id, "session"), "user": public_user(user)}


@router.post("/auth/login", dependencies=[Depends(rate_limit(30))])
def login(body: Login, db: Db):
    user = db.execute(select(User).where(User.email == body.email.lower())).scalar_one_or_none()
    # Same response for an unknown email and a wrong password.
    if user is None or not security.verify_password(body.password, user.password_hash):
        raise HTTPException(401, detail={"error": {"code": "BAD_CREDENTIALS", "message": "Email or password is incorrect."}})
    return {"token": security.issue_token(db, user.id, "session"), "user": public_user(user)}


@router.post("/auth/logout")
def logout(request: Request, db: Db, user: Me):
    security.revoke_token(db, request.state.raw_token)
    return {"ok": True}


@router.get("/me")
def me(user: Me):
    return {"user": public_user(user)}


@router.patch("/me")
def patch_me(body: ProfilePatch, db: Db, user: Me):
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(user, k, v)
    db.flush()
    return {"user": public_user(user)}


@router.post("/tokens", status_code=201)
def create_mcp_token(db: Db, user: Me):
    """A bearer token for MCP clients such as Claude Desktop, Cursor or MCP Inspector. Shown once."""
    return {"token": security.issue_token(db, user.id, "mcp")}


@router.post("/eval/token", status_code=200, dependencies=[Depends(rate_limit(600))])  # behind a proxy every caller shares one IP, so keep this generous
def eval_token(db: Db, body: EvalToken | None = None):
    """Test hook for the organisers' automated tests: a fresh user with the given profile and its bearer token."""
    p = body or EvalToken()
    lat, lng = geo.city_centre(p.city)
    uid = secrets.token_hex(6)
    user = User(email=f"eval-{uid}@eval.twiggy.local", password_hash=security.hash_password(secrets.token_hex(24)),
                name=f"Eval user {uid}", address=f"{p.city} (eval address)", lat=lat, lng=lng, city=p.city,
                diet=p.diet, allergens=p.allergens, budget=p.budget, is_eval=True)
    db.add(user)
    db.flush()
    return {"token": security.issue_token(db, user.id, "eval")}


# ---------------------------------------------------------------- commerce

def _refuse(ref: Refusal) -> HTTPException:
    status = 404 if ref.code == "NOT_FOUND" else 409 if ref.code.startswith("CONFIRMATION") or ref.code.startswith("CART") else 422
    return HTTPException(status, detail={"error": ref.to_dict()})


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Refusal as ref:
        raise _refuse(ref) from None


class AddItem(BaseModel):
    dish_id: str
    quantity: int = 1
    mode: str = "add"
    replace_cart: bool = False
    avoid_allergens: list[str] | None = None
    diet: str | None = None


class PreviewBody(BaseModel):
    acknowledge_over_budget: bool = False
    acknowledge_high_value: bool = False


class PlaceBody(BaseModel):
    confirmation_id: str


@router.get("/restaurants")
def restaurants(
    db: Db, user: Me, cuisine: str | None = None, veg_only: bool = False, max_price: int | None = None,
    min_rating: float | None = None, max_eta_minutes: int | None = None, min_spice: int | None = None,
    max_spice: int | None = None, q: str | None = None, city: str | None = None, open_only: bool = True,
    limit: int = 10,
):
    return _call(service.search_restaurants, db, user, cuisine=cuisine, veg_only=veg_only, max_price=max_price,
                 min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice, max_spice=max_spice,
                 query=q, city=city, open_only=open_only, limit=limit)


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, db: Db, user: Me, veg_only: bool = False, max_price: int | None = None,
         max_spice: int | None = None, include_unsafe: bool = False):
    return _call(service.get_menu, db, user, restaurant_id, veg_only=veg_only, max_price=max_price,
                 max_spice=max_spice, include_unsafe=include_unsafe)


@router.get("/cart")
def get_cart(db: Db, user: Me):
    return _call(service.view_cart, db, user)


@router.post("/cart/items")
def add_item(body: AddItem, db: Db, user: Me):
    return _call(service.add_to_cart, db, user, body.dish_id, body.quantity, body.mode, body.replace_cart,
                 body.avoid_allergens, body.diet)


@router.post("/orders/preview")
def preview(body: PreviewBody, db: Db, user: Me):
    return _call(service.preview_order, db, user, body.acknowledge_over_budget, body.acknowledge_high_value)


@router.post("/orders", status_code=201)
def place(body: PlaceBody, db: Db, user: Me):
    return _call(service.place_order, db, user, body.confirmation_id)


@router.get("/orders")
def orders(db: Db, user: Me):
    return {"orders": service.list_orders(db, user)}


@router.get("/orders/{order_id}")
def order(order_id: str, db: Db, user: Me):
    return _call(service.track_order, db, user, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, db: Db, user: Me):
    return _call(service.cancel_order, db, user, order_id)


@router.get("/usual")
def usual(db: Db, user: Me):
    return {"usual": service.usual_orders(db, user)}
