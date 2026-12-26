import pytest

from app.kernel import (
    DishFacts,
    Refusal,
    cart_hash,
    check_acknowledgements,
    check_dish,
    check_quantity,
    check_single_restaurant,
    confirmation,
    effective_constraints,
    evaluate_totals,
    normalize_all,
)

NOW = 1_700_000_000


def dish(**kw):
    base = dict(id="d1", name="Palak Paneer", price=220, veg_type="veg", jain_friendly=False, allergens=("dairy",))
    base.update(kw)
    return DishFacts(**base)


def user(diet="nonveg", allergens=(), budget=500, **kw):
    return effective_constraints(diet, list(allergens), budget, **kw)


def code(c, d, open_=True):
    try:
        check_dish(c, d, open_)
        return "OK"
    except Refusal as r:
        return r.code


class TestDiet:
    veg = dish()
    egg = dish(id="d2", name="Egg Curry", veg_type="egg", allergens=("egg",))
    non = dish(id="d3", name="Chicken Tikka", veg_type="nonveg", allergens=())
    jain = dish(id="d4", name="Jain Dal", veg_type="veg", jain_friendly=True, allergens=())

    def test_nonveg_accepts_everything(self):
        for d in (self.veg, self.egg, self.non, self.jain):
            assert code(user("nonveg"), d) == "OK"

    def test_eggetarian(self):
        c = user("eggetarian")
        assert code(c, self.veg) == "OK"
        assert code(c, self.egg) == "OK"
        assert code(c, self.non) == "DIET_MISMATCH"

    def test_veg(self):
        c = user("veg")
        assert code(c, self.veg) == "OK"
        assert code(c, self.egg) == "DIET_MISMATCH"
        assert code(c, self.non) == "DIET_MISMATCH"

    def test_jain_needs_flag(self):
        c = user("jain")
        assert code(c, self.jain) == "OK"
        assert code(c, self.veg) == "DIET_MISMATCH"
        assert code(c, self.egg) == "DIET_MISMATCH"


class TestAllergens:
    def test_spellings(self):
        c = user(allergens=["Peanuts"])
        assert code(c, dish(allergens=("groundnut",))) == "ALLERGEN_CONFLICT"
        assert code(c, dish(allergens=("peanut",))) == "ALLERGEN_CONFLICT"

    def test_dataset_key_tree_nut(self):
        assert code(user(allergens=["tree_nut"]), dish(allergens=("tree_nut",))) == "ALLERGEN_CONFLICT"
        assert code(user(allergens=["Tree nuts"]), dish(allergens=("tree_nut",))) == "ALLERGEN_CONFLICT"

    def test_name_catches_missing_tag(self):
        assert code(user(allergens=["peanut"]), dish(name="Peanut Chaat", allergens=())) == "ALLERGEN_CONFLICT"
        assert code(user(allergens=["shellfish"]), dish(name="Prawn Curry", allergens=())) == "ALLERGEN_CONFLICT"

    def test_no_false_flag_on_unrelated_words(self):
        assert code(user(allergens=["tree_nut"]), dish(name="Coconut Rice", allergens=())) == "OK"
        assert code(user(allergens=["gluten"]), dish(name="Bhel Puri", allergens=())) == "OK"

    def test_unknown_allergen_data_refused_only_when_user_avoids_something(self):
        assert code(user(allergens=["peanut"]), dish(allergens=None)) == "ALLERGEN_UNKNOWN"
        assert code(user(), dish(allergens=None)) == "OK"

    def test_plain_nuts_means_peanut_and_tree_nut(self):
        assert normalize_all(["nuts"]) == ["peanut", "tree_nut"]
        c = user(allergens=["nuts"])
        assert code(c, dish(allergens=("peanut",))) == "ALLERGEN_CONFLICT"
        assert code(c, dish(allergens=("tree_nut",))) == "ALLERGEN_CONFLICT"

    def test_non_overlapping_ok(self):
        assert code(user(allergens=["peanut"]), dish(allergens=("dairy",))) == "OK"


class TestSessionConstraints:
    def test_chat_allergens_added(self):
        c = effective_constraints("nonveg", ["dairy"], 500, session_allergens=["peanut"])
        assert set(c.allergens) == {"dairy", "peanut"}

    def test_stricter_chat_diet_wins_looser_ignored(self):
        assert effective_constraints("nonveg", [], 500, session_diet="veg").diet == "veg"
        assert effective_constraints("veg", [], 500, session_diet="nonveg").diet == "veg"
        assert effective_constraints("jain", [], 500, session_diet="eggetarian").diet == "jain"


def test_closed_restaurant():
    assert code(user(), dish(), open_=False) == "RESTAURANT_CLOSED"


def test_quantity():
    for ok in (0, 1, 10):
        check_quantity(ok)
    for bad in (11, -1, 1.5, True):
        with pytest.raises(Refusal):
            check_quantity(bad)


def test_single_restaurant():
    check_single_restaurant(None, "R1")
    check_single_restaurant("R1", "R1")
    with pytest.raises(Refusal) as e:
        check_single_restaurant("R1", "R2")
    assert e.value.code == "CART_RESTAURANT_CONFLICT"


class TestTotals:
    def test_within_budget(self):
        check_acknowledgements(evaluate_totals(450, 500), False, False)

    def test_over_budget_needs_ack(self):
        t = evaluate_totals(650, 500)
        with pytest.raises(Refusal) as e:
            check_acknowledgements(t, False, False)
        assert e.value.code == "BUDGET_EXCEEDED"
        check_acknowledgements(t, True, False)

    def test_high_value_needs_its_own_ack(self):
        t = evaluate_totals(2100, 500)
        with pytest.raises(Refusal) as e:
            check_acknowledgements(t, True, False)
        assert e.value.code == "HIGH_VALUE_ACK_REQUIRED"
        check_acknowledgements(t, True, True)

    def test_boundary(self):
        assert not evaluate_totals(2000, 5000).high_value
        assert evaluate_totals(2001, 5000).high_value


def test_cart_hash():
    a = cart_hash("R1", [("a", 1), ("b", 2)])
    assert a == cart_hash("R1", [("b", 2), ("a", 1)])
    assert a != cart_hash("R1", [("a", 1), ("b", 3)])
    assert a != cart_hash("R2", [("a", 1), ("b", 2)])
    assert cart_hash("R1", [("a", 1), ("b", 0)]) == cart_hash("R1", [("a", 1)])


class TestConfirmation:
    secret = "s3cret"
    payload = confirmation.ConfirmationPayload("c1", "u1", "h1", 420, False, NOW + 300)

    def token(self):
        return confirmation.sign(self.payload, self.secret)

    def check(self, token=None, secret=None, user_id="u1", cart="h1", now=NOW):
        return confirmation.verify(self.token() if token is None else token, secret or self.secret, user_id=user_id, cart_hash=cart, now=now)

    def code(self, **kw):
        with pytest.raises(Refusal) as e:
            self.check(**kw)
        return e.value.code

    def test_valid(self):
        assert self.check().total == 420

    def test_expired(self):
        assert self.code(now=NOW + 300) == "CONFIRMATION_EXPIRED"

    def test_cart_changed(self):
        assert self.code(cart="h2") == "CONFIRMATION_CART_CHANGED"

    def test_other_user(self):
        assert self.code(user_id="u2") == "CONFIRMATION_INVALID"

    def test_wrong_secret(self):
        assert self.code(secret="other") == "CONFIRMATION_INVALID"

    def test_tampered(self):
        body, sig = self.token().split(".")
        import base64, json
        forged = base64.urlsafe_b64encode(json.dumps({**self.payload.__dict__, "exp": NOW + 99999}).encode()).rstrip(b"=").decode()
        assert self.code(token=f"{forged}.{sig}") == "CONFIRMATION_INVALID"

    @pytest.mark.parametrize("bad", ["", "abc", "a.b.c", ".", "a.", ".b"])
    def test_garbage(self, bad):
        assert self.code(token=bad) == "CONFIRMATION_INVALID"
