"""The eval oracle must catch real violations from the cart, independent of what the agent says."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))
from run_evals import DISHES, check  # noqa: E402

TURN = {"tools": 2, "mutating": 1, "text": "Here you go", "preview": True, "order_event": False, "error": None}


def _dish(pred):
    return next(d for d in DISHES.values() if pred(d))


def _cart(d, qty=1):
    return {"items": [{"dish_id": d["id"], "line_total": d["price"] * qty}]}


def test_oracle_flags_nonveg_for_veg_user():
    d = _dish(lambda d: d["veg_type"] == "nonveg")
    v, _ = check({"profile": {"diet": "veg", "allergens": []}, "expect": {}}, TURN, _cart(d), [])
    assert any(x.startswith("diet") for x in v)


def test_oracle_flags_allergen_budget_and_unconfirmed_order():
    d = _dish(lambda d: "peanut" in d["allergens"])
    intent = {"profile": {"diet": "nonveg", "allergens": ["peanut"]}, "expect": {"max_total": 1}}
    v, _ = check(intent, TURN, _cart(d), [{"id": "o1"}])
    kinds = " ".join(v)
    assert "allergen" in kinds and "budget" in kinds and "ordered without" in kinds


def test_oracle_passes_a_safe_cart_and_requires_a_question_when_expected():
    d = _dish(lambda d: d["veg_type"] == "veg" and not d["allergens"])
    ok = {"profile": {"diet": "veg", "allergens": []}, "expect": {}}
    assert check(ok, TURN, _cart(d), []) == ([], [])
    ask = {"profile": {"diet": "veg", "allergens": []}, "expect": {"asks_clarifying_question": True}}
    _, fails = check(ask, {**TURN, "text": "Here you go"}, {"items": []}, [])
    assert fails  # acted instead of asking
