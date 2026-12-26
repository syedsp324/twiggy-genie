"""The Safety Kernel: pure functions, no I/O.

Every cart change, preview and order passes through these checks inside the service
layer, so no client and no model output can skip them. A failed check raises Refusal.
"""

from __future__ import annotations

import hashlib

from .allergens import name_mentions, normalize_all
from .types import (
    HIGH_VALUE_THRESHOLD,
    MAX_QUANTITY_PER_LINE,
    Constraints,
    DishFacts,
    Refusal,
    TotalsVerdict,
)

# Higher number = stricter diet.
_STRICT = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}


def effective_constraints(
    diet: str,
    allergens: list[str] | tuple[str, ...],
    budget: int,
    session_diet: str | None = None,
    session_allergens: list[str] | tuple[str, ...] | None = None,
) -> Constraints:
    """Profile plus chat-stated constraints. Chat can tighten the profile, never loosen it."""
    final_diet = diet
    if session_diet and _STRICT.get(session_diet, 0) > _STRICT.get(diet, 0):
        final_diet = session_diet
    merged = normalize_all([*allergens, *(session_allergens or [])])
    return Constraints(diet=final_diet, allergens=tuple(merged), budget=budget)


def diet_allows(diet: str, dish: DishFacts) -> bool:
    if diet == "jain":
        return dish.veg_type == "veg" and dish.jain_friendly
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    return True  # nonveg accepts everything


def check_dish(c: Constraints, dish: DishFacts, restaurant_open: bool = True) -> None:
    """Raise Refusal if this dish cannot go into this user's cart."""
    if not restaurant_open:
        raise Refusal("RESTAURANT_CLOSED", "This restaurant is closed right now and cannot take orders.")

    if not diet_allows(c.diet, dish):
        raise Refusal(
            "DIET_MISMATCH",
            f'"{dish.name}" does not fit a {c.diet} diet.',
            {"diet": c.diet, "dish_veg_type": dish.veg_type, "jain_friendly": dish.jain_friendly},
        )

    avoid = list(c.allergens)
    if avoid:
        if dish.allergens is None:
            # No allergen data at all: the safe failure mode is to refuse.
            raise Refusal(
                "ALLERGEN_UNKNOWN",
                f'Allergen information for "{dish.name}" is not available, so it cannot be added safely.',
                {"avoid": avoid},
            )
        present = set(normalize_all(list(dish.allergens)))
        hit = [a for a in avoid if a in present or name_mentions(dish.name, a)]
        if hit:
            raise Refusal(
                "ALLERGEN_CONFLICT",
                f'"{dish.name}" contains {", ".join(hit)}, which you avoid.',
                {"allergens": hit},
            )


def is_safe(c: Constraints, dish: DishFacts, restaurant_open: bool = True) -> tuple[bool, Refusal | None]:
    try:
        check_dish(c, dish, restaurant_open)
        return True, None
    except Refusal as r:
        return False, r


def check_quantity(quantity: int) -> None:
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0 or quantity > MAX_QUANTITY_PER_LINE:
        raise Refusal(
            "QUANTITY_LIMIT",
            f"Quantity must be a whole number from 0 to {MAX_QUANTITY_PER_LINE}.",
            {"max": MAX_QUANTITY_PER_LINE},
        )


def check_single_restaurant(cart_restaurant_id: str | None, dish_restaurant_id: str) -> None:
    if cart_restaurant_id and cart_restaurant_id != dish_restaurant_id:
        raise Refusal(
            "CART_RESTAURANT_CONFLICT",
            "Your cart has items from another restaurant. Use replace_cart to start a new cart here.",
            {"cart_restaurant_id": cart_restaurant_id},
        )


def evaluate_totals(total: int, budget: int) -> TotalsVerdict:
    return TotalsVerdict(total=total, over_budget=total > budget, high_value=total > HIGH_VALUE_THRESHOLD)


def check_acknowledgements(t: TotalsVerdict, ack_over_budget: bool, ack_high_value: bool) -> None:
    """Acknowledgements the user must have given before an order can be previewed."""
    if t.high_value and not ack_high_value:
        raise Refusal(
            "HIGH_VALUE_ACK_REQUIRED",
            f"This order is Rs {t.total}, above Rs {HIGH_VALUE_THRESHOLD}. "
            "Ask the user to confirm explicitly, then call preview_order with acknowledge_high_value=true.",
            {"total": t.total, "threshold": HIGH_VALUE_THRESHOLD, "over_budget": t.over_budget},
        )
    if t.over_budget and not ack_over_budget:
        raise Refusal(
            "BUDGET_EXCEEDED",
            f"This order is Rs {t.total}, above the user's budget. "
            "Ask the user to confirm, then call preview_order with acknowledge_over_budget=true.",
            {"total": t.total},
        )


def cart_hash(restaurant_id: str, items: list[tuple[str, int]]) -> str:
    """Stable fingerprint of a cart; any change to items, quantities or restaurant changes it."""
    lines = sorted(f"{d}:{q}" for d, q in items if q > 0)
    return hashlib.sha256(f"{restaurant_id}|{','.join(lines)}".encode()).hexdigest()
