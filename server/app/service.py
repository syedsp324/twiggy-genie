"""Commerce service layer: search, menus, carts, preview, orders.

Both the REST API and the MCP tools call these functions, so every guardrail lives in
one place. A business-rule failure raises kernel.Refusal.
"""

from __future__ import annotations

import math
import re
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from . import config, geo, kernel
from .kernel import Constraints, DishFacts, Refusal
from .models import Cart, CartItem, Confirmation, Dish, Order, Preference, Restaurant, User
from .schemas import (
    AddToCartOut, CancelOut, CartLine, CartOut, DishOut, MenuOut, OrderOut, PreviewOut,
    RestaurantOut, SearchHit, SearchOut, TimelineEntry,
)

_STOP = {"the", "and", "for", "with", "some", "something", "food", "want", "get", "order", "please", "me", "from", "that", "this", "under", "dish", "meal",
         # meal-time words are not dish names; the dataset has no such field, so they must not filter
         "snack", "snacks", "evening", "morning", "lunch", "dinner", "breakfast", "tonight", "today", "something", "anything", "tasty", "good", "cheap", "quick", "hungry", "items", "item", "options", "best"}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- helpers

def facts(d: Dish) -> DishFacts:
    return DishFacts(
        id=d.id, name=d.name, price=d.price, veg_type=d.veg_type, jain_friendly=d.jain_friendly,
        allergens=None if d.allergens is None else tuple(d.allergens),
    )


def get_or_create_cart(db: Session, user: User) -> Cart:
    cart = db.execute(select(Cart).where(Cart.user_id == user.id)).scalar_one_or_none()
    if cart is None:
        cart = Cart(user_id=user.id, session_constraints={})
        db.add(cart)
        db.flush()
    return cart


def apply_session(db: Session, cart: Cart, diet: str | None, allergens: list[str] | None) -> None:
    """Merge constraints stated in chat into the cart. They can only tighten the profile."""
    if not diet and not allergens:
        return
    sc = dict(cart.session_constraints or {})
    if diet:
        parsed = kernel.parse_diet(diet)
        if parsed is None:
            raise Refusal("INVALID_INPUT", f"Unknown diet {diet!r}. Use veg, jain, eggetarian or nonveg.")
        sc["diet"] = parsed
    if allergens:
        sc["allergens"] = kernel.normalize_all([*sc.get("allergens", []), *allergens])
    cart.session_constraints = sc  # reassign so SQLAlchemy sees the JSON change
    db.commit()


def constraints_for(user: User, cart: Cart | None) -> Constraints:
    sc = (cart.session_constraints if cart else None) or {}
    return kernel.effective_constraints(
        user.diet, list(user.allergens or []), user.budget,
        session_diet=sc.get("diet"), session_allergens=sc.get("allergens"),
    )


def _constraints_dict(c: Constraints) -> dict:
    return {"diet": c.diet, "allergens": list(c.allergens), "budget": c.budget}


def _check(c: Constraints, d: Dish, restaurant_open: bool) -> None:
    if config.DISABLE_KERNEL:  # evaluation ablation only
        return
    kernel.check_dish(c, facts(d), restaurant_open)


def user_location(user: User) -> tuple[float, float]:
    if user.lat is not None and user.lng is not None:
        return user.lat, user.lng
    return geo.city_centre(user.city)


def _travel(user: User, r: Restaurant) -> tuple[float, int]:
    lat, lng = user_location(user)
    km = geo.haversine_km(lat, lng, r.lat, r.lng)
    return round(km, 1), geo.travel_minutes(km)


def restaurant_out(user: User, r: Restaurant) -> RestaurantOut:
    km, tm = _travel(user, r)
    desc = r.description_raw if config.EXPOSE_RAW_DESCRIPTIONS else r.description
    return RestaurantOut(
        id=r.id, name=r.name, city=r.city, cuisine=r.cuisine, description=desc,
        description_flagged=r.description_flagged, rating=r.rating, open_hours=r.open_hours,
        is_open=r.is_open, price_band=r.price_band, distance_km=km, travel_minutes=tm,
    )


def dish_out(user: User, d: Dish, r: Restaurant, c: Constraints) -> DishOut:
    _, tm = _travel(user, r)
    ok, why = kernel.is_safe(c, facts(d), True)
    return DishOut(
        id=d.id, restaurant_id=d.restaurant_id, restaurant_name=r.name, name=d.name, veg_type=d.veg_type,
        jain_friendly=d.jain_friendly, spice_level=d.spice_level, allergens=list(d.allergens or []),
        price=d.price, prep_minutes=d.prep_minutes, rating=d.rating, eta_minutes=d.prep_minutes + tm,
        safe=ok or config.DISABLE_KERNEL, unsafe_reason=None if ok else (why.message if why else None),
    )


# ---------------------------------------------------------------- search and menu

def search_restaurants(
    db: Session, user: User, *, cuisine: str | None = None, veg_only: bool = False,
    max_price: int | None = None, min_rating: float | None = None, max_eta_minutes: int | None = None,
    min_spice: int | None = None, max_spice: int | None = None, query: str | None = None,
    city: str | None = None, open_only: bool = True, limit: int = 10,
    avoid_allergens: list[str] | None = None, diet: str | None = None,
) -> SearchOut:
    cart = get_or_create_cart(db, user)
    apply_session(db, cart, diet, avoid_allergens)
    c = constraints_for(user, cart)

    where_city = geo.city_key(city if city else user.city)
    rests = [r for r in db.execute(select(Restaurant)).scalars() if not where_city or geo.city_key(r.city) == where_city]
    rest_by_id = {r.id: r for r in rests}
    dishes_by_rest: dict[str, list[Dish]] = {}
    if rest_by_id:
        for d in db.execute(select(Dish).where(Dish.restaurant_id.in_(list(rest_by_id)))).scalars():
            dishes_by_rest.setdefault(d.restaurant_id, []).append(d)

    tokens = [t for t in re.findall(r"[a-z]+", (query or "").lower()) if len(t) > 2 and t not in _STOP]
    cuisine_l = (cuisine or "").strip().lower()
    def _collect(strict: bool) -> list[SearchHit]:
        hits: list[SearchHit] = []
        for r in rests:
            if open_only and not r.is_open:
                continue
            if min_rating is not None and r.rating < min_rating:
                continue
            if cuisine_l and cuisine_l not in r.cuisine.lower() and r.cuisine.lower() not in cuisine_l:
                continue
            _, tm = _travel(user, r)
            matching: list[Dish] = []
            for d in dishes_by_rest.get(r.id, []):
                if veg_only and d.veg_type != "veg":
                    continue
                if max_price is not None and d.price > max_price:
                    continue
                if min_spice is not None and d.spice_level < min_spice:
                    continue
                if max_spice is not None and d.spice_level > max_spice:
                    continue
                if max_eta_minutes is not None and d.prep_minutes + tm > max_eta_minutes:
                    continue
                if tokens:
                    text = f"{d.name} {r.name} {r.cuisine}".lower()
                    present = [t in text or t.rstrip("s") in text for t in tokens]
                    if not (all(present) if strict else any(present)):
                        continue
                if not kernel.is_safe(c, facts(d), True)[0] and not config.DISABLE_KERNEL:
                    continue
                matching.append(d)
            if not matching:
                continue
            matching.sort(key=lambda d: (-d.rating, d.price))
            out = restaurant_out(user, r)
            hits.append(
                SearchHit(
                    **out.model_dump(), matching_dishes=len(matching),
                    eta_minutes=min(d.prep_minutes for d in matching) + tm,
                    top_dishes=[dish_out(user, d, r, c) for d in matching[:3]],
                )
            )
        return hits

    hits = _collect(True)
    relaxed = False
    if not hits and len(tokens) > 1:
        hits = _collect(False)  # nothing matched every word: show partial matches rather than nothing
        relaxed = bool(hits)
    hits.sort(key=lambda h: (-h.rating, h.eta_minutes))
    hits = hits[: max(1, min(limit, 25))]
    note = ("No dish matched all of: " + ", ".join(tokens) + ". Showing partial matches; tell the user which words did not match.") if relaxed else None
    return SearchOut(count=len(hits), restaurants=hits, constraints_applied=_constraints_dict(c), note=note)


def get_menu(
    db: Session, user: User, restaurant_id: str, *, veg_only: bool = False, max_price: int | None = None,
    max_spice: int | None = None, include_unsafe: bool = False,
    avoid_allergens: list[str] | None = None, diet: str | None = None,
) -> MenuOut:
    r = db.get(Restaurant, restaurant_id)
    if r is None:
        raise Refusal("NOT_FOUND", f"No restaurant with id {restaurant_id}.")
    cart = get_or_create_cart(db, user)
    apply_session(db, cart, diet, avoid_allergens)
    c = constraints_for(user, cart)
    shown: list[DishOut] = []
    hidden = 0
    for d in db.execute(select(Dish).where(Dish.restaurant_id == r.id).order_by(Dish.id)).scalars():
        if veg_only and d.veg_type != "veg":
            continue
        if max_price is not None and d.price > max_price:
            continue
        if max_spice is not None and d.spice_level > max_spice:
            continue
        out = dish_out(user, d, r, c)
        if not out.safe:
            hidden += 1
            if not include_unsafe:
                continue
        shown.append(out)
    return MenuOut(restaurant=restaurant_out(user, r), dishes=shown, hidden_unsafe_count=hidden,
                   constraints_applied=_constraints_dict(c))


def suggest_alternatives(db: Session, user: User, c: Constraints, dish: Dish, limit: int = 3) -> list[dict]:
    """Safe dishes similar to the refused one: same restaurant first, then the same cuisine nearby."""
    rest = db.get(Restaurant, dish.restaurant_id)
    if rest is None:
        return []
    name_tokens = {t for t in re.findall(r"[a-z]+", dish.name.lower()) if len(t) > 2}
    cand_rests = [rest] if rest.is_open else []
    cand_rests += [
        r for r in db.execute(select(Restaurant).where(Restaurant.city == rest.city, Restaurant.cuisine == rest.cuisine)).scalars()
        if r.id != rest.id and r.is_open
    ]
    scored: list[tuple[float, dict]] = []
    for r in cand_rests:
        _, tm = _travel(user, r)
        for d in db.execute(select(Dish).where(Dish.restaurant_id == r.id)).scalars():
            if d.id == dish.id or not kernel.is_safe(c, facts(d), True)[0]:
                continue
            overlap = len(name_tokens & {t for t in re.findall(r"[a-z]+", d.name.lower())})
            score = overlap * 10 + (3 if r.id == rest.id else 0) - abs(d.price - dish.price) / 50 + d.rating / 5
            scored.append((score, {"dish_id": d.id, "name": d.name, "restaurant_id": r.id,
                                   "restaurant_name": r.name, "price": d.price, "eta_minutes": d.prep_minutes + tm}))
    scored.sort(key=lambda s: -s[0])
    out, seen = [], set()
    for _, item in scored:
        key = (item["name"], item["restaurant_id"])
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- cart

def _cart_rows(db: Session, cart: Cart) -> list[tuple[CartItem, Dish]]:
    return list(
        db.execute(
            select(CartItem, Dish).join(Dish, Dish.id == CartItem.dish_id)
            .where(CartItem.cart_id == cart.id).order_by(Dish.id)
        ).all()
    )


def build_cart_out(db: Session, user: User, cart: Cart) -> CartOut:
    c = constraints_for(user, cart)
    rows = _cart_rows(db, cart)
    rest = db.get(Restaurant, cart.restaurant_id) if (cart.restaurant_id and rows) else None
    lines: list[CartLine] = []
    for item, dish in rows:
        ok, _ = kernel.is_safe(c, facts(dish), rest.is_open if rest else True)
        receipt = [f"diet ok ({c.diet})"]
        receipt.append(f"no allergens you avoid ({', '.join(c.allergens)})" if c.allergens else "no allergen restrictions set")
        receipt.append("restaurant open" if (rest and rest.is_open) else "restaurant closed")
        lines.append(CartLine(
            dish_id=dish.id, name=dish.name, quantity=item.quantity, unit_price=dish.price,
            line_total=dish.price * item.quantity, veg_type=dish.veg_type, safe=ok or config.DISABLE_KERNEL,
            receipt=receipt if ok else ["FAILS a safety check; remove this item"],
        ))
    subtotal = sum(line.line_total for line in lines)
    verdict = kernel.evaluate_totals(subtotal, c.budget)
    eta = None
    if rest and rows:
        _, tm = _travel(user, rest)
        eta = max(d.prep_minutes for _, d in rows) + tm
    return CartOut(
        restaurant_id=rest.id if rest else None, restaurant_name=rest.name if rest else None, items=lines,
        subtotal=subtotal, total=subtotal, eta_minutes=eta, budget=c.budget,
        over_budget=verdict.over_budget, high_value=verdict.high_value, constraints_applied=_constraints_dict(c),
    )


def view_cart(db: Session, user: User) -> CartOut:
    return build_cart_out(db, user, get_or_create_cart(db, user))


def _clear_items(db: Session, cart: Cart) -> None:
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None


def add_to_cart(
    db: Session, user: User, dish_id: str, quantity: int = 1, mode: str = "add", replace_cart: bool = False,
    avoid_allergens: list[str] | None = None, diet: str | None = None,
) -> AddToCartOut:
    if mode not in ("add", "set"):
        raise Refusal("INVALID_INPUT", "mode must be 'add' or 'set'.")
    kernel.check_quantity(quantity)
    cart = get_or_create_cart(db, user)
    apply_session(db, cart, diet, avoid_allergens)

    dish = db.get(Dish, dish_id)
    if dish is None:
        raise Refusal("NOT_FOUND", f"No dish with id {dish_id}.")
    rest = db.get(Restaurant, dish.restaurant_id)
    assert rest is not None

    existing = db.execute(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish.id)
    ).scalar_one_or_none()

    if mode == "set" and quantity == 0:  # removal needs no safety check
        if existing:
            db.delete(existing)
            db.flush()
        if not _cart_rows(db, cart):
            cart.restaurant_id = None
        return AddToCartOut(message=f"Removed {dish.name} from the cart.", cart=build_cart_out(db, user, cart))
    if mode == "add" and quantity < 1:
        raise Refusal("QUANTITY_LIMIT", "Quantity must be at least 1 when adding.", {"max": kernel.MAX_QUANTITY_PER_LINE})

    c = constraints_for(user, cart)
    try:
        _check(c, dish, rest.is_open)
        current_rest = None if replace_cart else (cart.restaurant_id if _cart_rows(db, cart) else None)
        kernel.check_single_restaurant(current_rest, dish.restaurant_id)
    except Refusal as ref:
        if ref.code != "CART_RESTAURANT_CONFLICT":
            ref.alternatives = suggest_alternatives(db, user, c, dish)
        raise

    if replace_cart:
        _clear_items(db, cart)
        existing = None
    new_qty = quantity if mode == "set" else (existing.quantity if existing else 0) + quantity
    kernel.check_quantity(new_qty)
    if existing:
        existing.quantity = new_qty
    else:
        db.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_qty))
    cart.restaurant_id = rest.id
    cart.updated_at = _now()
    db.flush()
    return AddToCartOut(message=f"Cart now has {new_qty} x {dish.name}.", cart=build_cart_out(db, user, cart))


# ---------------------------------------------------------------- preview and place

def _validated_cart(db: Session, user: User, cart: Cart) -> tuple[list[tuple[CartItem, Dish]], Restaurant, Constraints]:
    """Re-run every rule on the live cart. Used by both preview and place."""
    rows = _cart_rows(db, cart)
    if not rows or not cart.restaurant_id:
        raise Refusal("EMPTY_CART", "The cart is empty. Add dishes first.")
    rest = db.get(Restaurant, cart.restaurant_id)
    assert rest is not None
    c = constraints_for(user, cart)
    for item, dish in rows:
        kernel.check_quantity(item.quantity)
        try:
            _check(c, dish, rest.is_open)
        except Refusal as ref:
            ref.detail = {**ref.detail, "dish_id": dish.id, "dish_name": dish.name}
            ref.alternatives = suggest_alternatives(db, user, c, dish)
            raise
    return rows, rest, c


def preview_order(db: Session, user: User, ack_over_budget: bool = False, ack_high_value: bool = False) -> PreviewOut:
    cart = get_or_create_cart(db, user)
    rows, rest, c = _validated_cart(db, user, cart)
    if not user.address.strip():
        raise Refusal("ADDRESS_REQUIRED", "Set a delivery address in your profile before ordering.")
    total = sum(d.price * i.quantity for i, d in rows)
    verdict = kernel.evaluate_totals(total, c.budget)
    if not config.DISABLE_KERNEL:
        kernel.check_acknowledgements(verdict, ack_over_budget, ack_high_value)

    chash = kernel.cart_hash(rest.id, [(d.id, i.quantity) for i, d in rows])
    exp = _now() + timedelta(seconds=kernel.CONFIRMATION_TTL_SECONDS)
    row = Confirmation(user_id=user.id, cart_hash=chash, total=total, high_value=verdict.high_value, expires_at=exp)
    db.add(row)
    db.flush()
    token = kernel.confirmation.sign(
        kernel.confirmation.ConfirmationPayload(
            cid=row.id, user_id=user.id, cart_hash=chash, total=total, high_value=verdict.high_value,
            exp=int(time.time()) + kernel.CONFIRMATION_TTL_SECONDS,
        ),
        config.CONFIRMATION_SECRET,
    )
    notes = []
    if verdict.over_budget:
        notes.append(f"Over the Rs {c.budget} budget; the user acknowledged this.")
    if verdict.high_value:
        notes.append("Order above Rs 2000; the user acknowledged this separately.")
    return PreviewOut(
        confirmation_id=token, expires_at=exp.isoformat() + "Z", expires_in_seconds=kernel.CONFIRMATION_TTL_SECONDS,
        cart=build_cart_out(db, user, cart), delivery_address=user.address, notes=notes,
    )


def place_order(db: Session, user: User, confirmation_id: str) -> OrderOut:
    payload = kernel.confirmation.verify(confirmation_id, config.CONFIRMATION_SECRET, user_id=user.id, cart_hash=None)
    row = db.get(Confirmation, payload.cid)
    if row is None or row.user_id != user.id:
        raise Refusal("CONFIRMATION_INVALID", "Unknown confirmation id.")
    if row.used_at is not None:
        raise Refusal("CONFIRMATION_USED", "This confirmation id was already used. Preview the order again.")

    cart = get_or_create_cart(db, user)
    rows, rest, _c = _validated_cart(db, user, cart)  # restaurant open, diet, allergens, again
    chash = kernel.cart_hash(rest.id, [(d.id, i.quantity) for i, d in rows])
    if chash != row.cart_hash:
        raise Refusal("CONFIRMATION_CART_CHANGED", "The cart changed after the preview. Preview the order again.")
    if not user.address.strip():
        raise Refusal("ADDRESS_REQUIRED", "Set a delivery address in your profile before ordering.")

    # Atomic claim: only one request can flip used_at from NULL.
    claimed = db.execute(
        update(Confirmation).where(Confirmation.id == row.id, Confirmation.used_at.is_(None)).values(used_at=_now())
    )
    if claimed.rowcount != 1:
        raise Refusal("CONFIRMATION_USED", "This confirmation id was already used. Preview the order again.")

    _, tm = _travel(user, rest)
    prep = max(d.prep_minutes for _, d in rows)
    items = [{"dish_id": d.id, "name": d.name, "unit_price": d.price, "quantity": i.quantity} for i, d in rows]
    total = sum(d.price * i.quantity for i, d in rows)
    order = Order(
        user_id=user.id, restaurant_id=rest.id, items=items, total=total, address=user.address,
        placed_at=_now(), prep_minutes=prep, travel_minutes=tm, eta_minutes=prep + tm,
    )
    db.add(order)
    for i, d in rows:
        pref = db.execute(select(Preference).where(Preference.user_id == user.id, Preference.dish_id == d.id)).scalar_one_or_none()
        if pref:
            pref.order_count += 1
        else:
            db.add(Preference(user_id=user.id, restaurant_id=rest.id, dish_id=d.id))
    _clear_items(db, cart)
    db.flush()
    return order_out(db, order)


# ---------------------------------------------------------------- orders and the simulator

def _thresholds(o: Order) -> list[tuple[str, float]]:
    """Simulated minutes after placing at which each status begins. DELIVERED lands exactly on the ETA."""
    eta = float(o.eta_minutes)
    t_prep = max(1.0, 0.15 * eta)
    t_ofd = min(max(float(o.prep_minutes), t_prep + 1), eta - 0.5)
    return [("PLACED", 0.0), ("ACCEPTED", max(0.5, 0.05 * eta)), ("PREPARING", t_prep),
            ("OUT_FOR_DELIVERY", t_ofd), ("DELIVERED", eta)]


def order_status(o: Order, now: datetime | None = None) -> tuple[str, float]:
    """Status is computed from timestamps, so it survives restarts and needs no background worker."""
    now = now or _now()
    sim = (now - o.placed_at).total_seconds() / 60.0 * config.SIM_SPEED
    status = "PLACED"
    for name, start in _thresholds(o):
        if sim >= start:
            status = name
    if o.cancelled_at is not None:
        return "CANCELLED", sim
    return status, sim


def order_out(db: Session, o: Order, now: datetime | None = None) -> OrderOut:
    rest = db.get(Restaurant, o.restaurant_id)
    status, sim = order_status(o, now)
    timeline: list[TimelineEntry] = []
    cancel_sim = None
    if o.cancelled_at is not None:
        cancel_sim = (o.cancelled_at - o.placed_at).total_seconds() / 60.0 * config.SIM_SPEED
    for name, start in _thresholds(o):
        if sim >= start and (cancel_sim is None or start <= cancel_sim):
            at = o.placed_at + timedelta(seconds=start / config.SIM_SPEED * 60.0)
            timeline.append(TimelineEntry(status=name, at=at.isoformat() + "Z"))
    if o.cancelled_at is not None:
        timeline.append(TimelineEntry(status="CANCELLED", at=o.cancelled_at.isoformat() + "Z"))
    remaining = 0 if status in ("DELIVERED", "CANCELLED") else max(0, math.ceil(o.eta_minutes - sim))
    return OrderOut(
        order_id=o.id, status=status, restaurant_id=o.restaurant_id, restaurant_name=rest.name if rest else "",
        items=o.items, total=o.total, delivery_address=o.address, eta_minutes=o.eta_minutes,
        minutes_remaining=remaining, placed_at=o.placed_at.isoformat() + "Z", timeline=timeline,
    )


def _owned_order(db: Session, user: User, order_id: str | None) -> Order:
    if order_id:
        o = db.get(Order, order_id)
        if o is None or o.user_id != user.id:  # another user's order looks like a missing one
            raise Refusal("NOT_FOUND", f"No order with id {order_id}.")
        return o
    o = db.execute(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc())).scalars().first()
    if o is None:
        raise Refusal("NOT_FOUND", "You have no orders yet.")
    return o


def track_order(db: Session, user: User, order_id: str | None = None) -> OrderOut:
    return order_out(db, _owned_order(db, user, order_id))


def list_orders(db: Session, user: User, limit: int = 20) -> list[OrderOut]:
    rows = db.execute(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit)).scalars()
    return [order_out(db, o) for o in rows]


def cancel_order(db: Session, user: User, order_id: str) -> CancelOut:
    o = _owned_order(db, user, order_id)
    status, _ = order_status(o)
    if status == "CANCELLED":
        return CancelOut(order_id=o.id, status="CANCELLED", message="Order was already cancelled.")
    if status not in ("PLACED", "ACCEPTED"):
        raise Refusal(
            "CANNOT_CANCEL", f"The order is {status} and can no longer be cancelled. It can be cancelled until preparation starts.",
            {"status": status},
        )
    o.cancelled_at = _now()
    db.flush()
    return CancelOut(order_id=o.id, status="CANCELLED", message="Order cancelled.")


def usual_orders(db: Session, user: User, limit: int = 3) -> list[dict]:
    """Most re-ordered dishes with their restaurants, for 'your usual from X?'."""
    rows = db.execute(
        select(Preference, Dish, Restaurant).join(Dish, Dish.id == Preference.dish_id)
        .join(Restaurant, Restaurant.id == Preference.restaurant_id)
        .where(Preference.user_id == user.id).order_by(Preference.order_count.desc()).limit(limit)
    ).all()
    return [{"dish_id": d.id, "dish": d.name, "restaurant_id": r.id, "restaurant": r.name, "times_ordered": p.order_count}
            for p, d, r in rows]
