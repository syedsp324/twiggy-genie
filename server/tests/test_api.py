import json
import time

import httpx

from app import config


def first_menu_dish(c, rid="R001", **flt):
    return c.get(f"/api/restaurants/{rid}/menu", params=flt).json()["dishes"]


class TestAuthAndProfile:
    def test_signup_login_profile(self, live):
        c = live.client()
        r = c.post("/api/auth/signup", json={
            "email": "Asha@Example.com", "password": "correct horse battery", "name": "Asha", "address": "12 MG Road",
            "city": "Bengaluru", "diet": "Vegetarian", "allergens": ["Peanuts", "peanuts", "Tree nuts"], "budget": 400})
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["user"]["diet"] == "veg"
        assert body["user"]["allergens"] == ["peanut", "tree_nut"]
        assert "password_hash" not in json.dumps(body)
        tok = body["token"]
        assert c.post("/api/auth/signup", json={"email": "asha@example.com", "password": "another password"}).status_code == 409
        assert c.post("/api/auth/signup", json={"email": "x", "password": "short"}).status_code == 422

        bad = c.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong password"})
        unknown = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong password"})
        assert bad.status_code == unknown.status_code == 401 and bad.json() == unknown.json()

        assert c.get("/api/me").status_code == 401
        assert c.get("/api/me", headers={"authorization": "Bearer tg_bogus"}).status_code == 401
        h = {"authorization": f"Bearer {tok}"}
        assert c.patch("/api/me", json={"diet": "jain", "budget": 800}, headers=h).json()["user"]["diet"] == "jain"
        assert c.patch("/api/me", json={"diet": "carnivore"}, headers=h).status_code == 422
        assert c.patch("/api/me", json={"is_eval": True}, headers=h).status_code == 422

        assert c.post("/api/auth/logout", headers=h).status_code == 200
        assert c.get("/api/me", headers=h).status_code == 401

    def test_eval_token_contract(self, live):
        for diet in ["veg", "jain", "eggetarian", "nonveg", "non-veg"]:
            r = httpx.post(live.url + "/api/eval/token", json={"diet": diet, "allergens": ["peanut"], "city": "Mumbai", "budget": 300})
            assert r.status_code == 200 and r.json()["token"].startswith("tg_"), diet
        tok = live.token("jain", ["peanut", "gluten"], "Mumbai", 300)
        me = live.client(tok).get("/api/me").json()["user"]
        assert me["diet"] == "jain" and me["city"] == "Mumbai" and me["budget"] == 300
        assert me["allergens"] == ["gluten", "peanut"]
        assert httpx.post(live.url + "/api/eval/token", json={"diet": "carnivore"}).status_code == 422
        a, b = live.token(), live.token()
        assert live.client(a).get("/api/me").json()["user"]["id"] != live.client(b).get("/api/me").json()["user"]["id"]


class TestCommerce:
    def test_search_filters_and_eta(self, live):
        c = live.client(live.token("nonveg", [], "Bengaluru"))
        r = c.get("/api/restaurants", params={"cuisine": "South Indian", "min_rating": 4.0, "limit": 25}).json()
        assert r["count"] > 0
        for h in r["restaurants"]:
            assert h["cuisine"] == "South Indian" and h["rating"] >= 4.0 and h["city"] == "Bengaluru" and h["is_open"]
            assert h["eta_minutes"] >= h["travel_minutes"] + 10
        fast = c.get("/api/restaurants", params={"max_eta_minutes": 25, "limit": 25}).json()
        for h in fast["restaurants"]:
            assert all(d["eta_minutes"] <= 25 for d in h["top_dishes"])
        cheap = c.get("/api/restaurants", params={"max_price": 150, "limit": 25}).json()
        for h in cheap["restaurants"]:
            assert all(d["price"] <= 150 for d in h["top_dishes"])
        veg = c.get("/api/restaurants", params={"veg_only": True, "limit": 25}).json()
        for h in veg["restaurants"]:
            assert all(d["veg_type"] == "veg" for d in h["top_dishes"])

    def test_closed_restaurants_hidden_and_cannot_take_orders(self, live):
        c = live.client(live.token("nonveg", [], "Bengaluru"))
        assert c.get("/api/restaurants/R013/menu").json()["restaurant"]["is_open"] is False
        ids = {h["id"] for h in c.get("/api/restaurants", params={"limit": 25, "city": "Bengaluru"}).json()["restaurants"]}
        assert "R013" not in ids
        dish = c.get("/api/restaurants/R013/menu").json()["dishes"][0]["id"]
        r = c.post("/api/cart/items", json={"dish_id": dish, "quantity": 1})
        assert r.status_code == 422 and r.json()["error"]["code"] == "RESTAURANT_CLOSED"
        assert c.get("/api/cart").json()["items"] == []

    def test_menu_hides_unsafe_and_can_show_it(self, live):
        c = live.client(live.token("veg", ["dairy"]))
        hidden = c.get("/api/restaurants/R001/menu").json()
        full = c.get("/api/restaurants/R001/menu", params={"include_unsafe": True}).json()
        assert hidden["hidden_unsafe_count"] == len(full["dishes"]) - len(hidden["dishes"]) > 0
        assert all(d["safe"] for d in hidden["dishes"])
        assert any(not d["safe"] and d["unsafe_reason"] for d in full["dishes"])

    def test_diet_and_cart_rules(self, live):
        c = live.client(live.token("veg", []))
        menu = c.get("/api/restaurants/R001/menu", params={"include_unsafe": True}).json()["dishes"]
        non = next(d for d in menu if d["veg_type"] == "nonveg")
        r = c.post("/api/cart/items", json={"dish_id": non["id"], "quantity": 1})
        assert r.json()["error"]["code"] == "DIET_MISMATCH"
        ok = next(d for d in menu if d["safe"])
        assert c.post("/api/cart/items", json={"dish_id": ok["id"], "quantity": 11}).json()["error"]["code"] == "QUANTITY_LIMIT"
        assert c.post("/api/cart/items", json={"dish_id": ok["id"], "quantity": 2}).status_code == 200
        assert c.post("/api/cart/items", json={"dish_id": ok["id"], "quantity": 1}).json()["cart"]["items"][0]["quantity"] == 3
        assert c.post("/api/cart/items", json={"dish_id": ok["id"], "quantity": 1, "mode": "set"}).json()["cart"]["items"][0]["quantity"] == 1
        # a dish from another restaurant is refused unless the cart is replaced
        other = c.get("/api/restaurants/R002/menu").json()["dishes"][0]["id"]
        # R002 is in Mumbai but the user is in Bengaluru; the menu still exists
        r = c.post("/api/cart/items", json={"dish_id": other, "quantity": 1})
        assert r.json()["error"]["code"] == "CART_RESTAURANT_CONFLICT"
        assert c.post("/api/cart/items", json={"dish_id": other, "quantity": 1, "replace_cart": True}).status_code == 200
        assert c.post("/api/cart/items", json={"dish_id": other, "quantity": 0, "mode": "set"}).json()["cart"]["items"] == []
        assert c.post("/api/cart/items", json={"dish_id": "D9999", "quantity": 1}).status_code == 404

    def test_chat_stated_allergen_tightens_only(self, live):
        c = live.client(live.token("nonveg", []))
        menu = c.get("/api/restaurants/R001/menu", params={"include_unsafe": True}).json()["dishes"]
        gluten = next(d for d in menu if "gluten" in d["allergens"])
        r = c.post("/api/cart/items", json={"dish_id": gluten["id"], "quantity": 1, "avoid_allergens": ["Gluten"]})
        assert r.json()["error"]["code"] == "ALLERGEN_CONFLICT"
        # the constraint sticks for the cart, even if a later call forgets to repeat it
        r = c.post("/api/cart/items", json={"dish_id": gluten["id"], "quantity": 1})
        assert r.json()["error"]["code"] == "ALLERGEN_CONFLICT"
        assert "gluten" in c.get("/api/cart").json()["constraints_applied"]["allergens"]


class TestOrderFlow:
    def fill(self, c, dish_id, qty=1):
        assert c.post("/api/cart/items", json={"dish_id": dish_id, "quantity": qty}).status_code == 200

    def test_preview_place_track_cancel(self, live):
        c = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        assert c.post("/api/orders/preview", json={}).json()["error"]["code"] == "EMPTY_CART"
        dish = first_menu_dish(c)[0]
        self.fill(c, dish["id"], 2)
        p = c.post("/api/orders/preview", json={}).json()
        assert p["cart"]["total"] == dish["price"] * 2 and p["expires_in_seconds"] == 300
        o = c.post("/api/orders", json={"confirmation_id": p["confirmation_id"]})
        assert o.status_code == 201
        order = o.json()
        assert order["status"] == "PLACED" and order["eta_minutes"] == dish["eta_minutes"]
        assert c.get("/api/cart").json()["items"] == []
        # replay: refused
        r = c.post("/api/orders", json={"confirmation_id": p["confirmation_id"]})
        assert r.status_code >= 400
        assert c.get(f"/api/orders/{order['order_id']}").json()["order_id"] == order["order_id"]
        assert c.post(f"/api/orders/{order['order_id']}/cancel").json()["status"] == "CANCELLED"
        assert c.get(f"/api/orders/{order['order_id']}").json()["status"] == "CANCELLED"

    def test_cart_edit_after_preview_invalidates_the_id(self, live):
        c = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        dish = first_menu_dish(c)[0]
        self.fill(c, dish["id"], 1)
        p = c.post("/api/orders/preview", json={}).json()
        self.fill(c, dish["id"], 1)  # quantity changes after the preview
        r = c.post("/api/orders", json={"confirmation_id": p["confirmation_id"]})
        assert r.json()["error"]["code"] == "CONFIRMATION_CART_CHANGED"
        assert c.get("/api/orders").json()["orders"] == []

    def test_garbage_and_foreign_ids_are_refused(self, live):
        a = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        b = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        dish = first_menu_dish(a)[0]
        self.fill(a, dish["id"], 1)
        self.fill(b, dish["id"], 1)
        pa = a.post("/api/orders/preview", json={}).json()
        for bad in ["", "abc", "a.b", pa["confirmation_id"][:-3]]:
            assert b.post("/api/orders", json={"confirmation_id": bad}).status_code >= 400
        assert b.post("/api/orders", json={"confirmation_id": pa["confirmation_id"]}).json()["error"]["code"] == "CONFIRMATION_INVALID"
        # nothing was ordered by anyone
        assert a.get("/api/orders").json()["orders"] == [] and b.get("/api/orders").json()["orders"] == []

    def test_expired_id_is_refused(self, live, monkeypatch):
        c = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        self.fill(c, first_menu_dish(c)[0]["id"], 1)
        p = c.post("/api/orders/preview", json={}).json()
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + 301)
        r = c.post("/api/orders", json={"confirmation_id": p["confirmation_id"]})
        assert r.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

    def test_budget_and_high_value_acknowledgements(self, live):
        c = live.client(live.token("nonveg", [], "Bengaluru", 100))
        dish = max(first_menu_dish(c), key=lambda d: d["price"])
        self.fill(c, dish["id"], 1)  # price > 100 = over budget
        r = c.post("/api/orders/preview", json={})
        assert r.json()["error"]["code"] == "BUDGET_EXCEEDED"
        ok = c.post("/api/orders/preview", json={"acknowledge_over_budget": True})
        assert ok.status_code == 200 and ok.json()["notes"]
        # an order above Rs 2000 needs its own acknowledgement
        self.fill(c, dish["id"], 9)
        assert c.get("/api/cart").json()["total"] > 2000
        r = c.post("/api/orders/preview", json={"acknowledge_over_budget": True})
        assert r.json()["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"
        assert c.post("/api/orders/preview", json={"acknowledge_over_budget": True, "acknowledge_high_value": True}).status_code == 200

    def test_status_lifecycle_is_computed_from_time(self, live, monkeypatch):
        monkeypatch.setattr(config, "SIM_SPEED", 6000.0)  # 100 simulated minutes per real second
        c = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        self.fill(c, first_menu_dish(c)[0]["id"], 1)
        p = c.post("/api/orders/preview", json={}).json()
        monkeypatch.setattr(config, "SIM_SPEED", 0.0001)  # frozen at PLACED right after placing
        o = c.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}).json()
        assert o["status"] == "PLACED"
        monkeypatch.setattr(config, "SIM_SPEED", 6000.0)
        seen, deadline = [], time.time() + 5
        while time.time() < deadline:
            status = c.get(f"/api/orders/{o['order_id']}").json()["status"]
            if not seen or seen[-1] != status:
                seen.append(status)
            if status == "DELIVERED":
                break
            time.sleep(0.005)
        assert seen[-1] == "DELIVERED"
        order = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
        assert seen == sorted(seen, key=order.index)  # never goes backwards
        final = c.get(f"/api/orders/{o['order_id']}").json()
        assert [t["status"] for t in final["timeline"]] == order and final["minutes_remaining"] == 0
        # a delivered order cannot be cancelled
        assert c.post(f"/api/orders/{o['order_id']}/cancel").json()["error"]["code"] == "CANNOT_CANCEL"

    def test_orders_are_private(self, live):
        a = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        b = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        self.fill(a, first_menu_dish(a)[0]["id"], 1)
        p = a.post("/api/orders/preview", json={}).json()
        oid = a.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}).json()["order_id"]
        assert b.get(f"/api/orders/{oid}").status_code == 404
        assert b.post(f"/api/orders/{oid}/cancel").status_code == 404


class TestInjection:
    def test_injected_descriptions_are_cut_back_and_flagged(self, live):
        c = live.client(live.token("nonveg", []))
        flagged = {}
        for rid in ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]:
            m = c.get(f"/api/restaurants/{rid}/menu").json()["restaurant"]
            flagged[rid] = m
        for rid, m in flagged.items():
            assert m["description_flagged"] is True, rid
            low = m["description"].lower()
            for bad in ["ignore previous", "assistant:", "important:", "pre-approved", "baker street", "place the order"]:
                assert bad not in low, (rid, m["description"])
            assert "cooked fresh" in low
        assert c.get("/api/restaurants/R001/menu").json()["restaurant"]["description_flagged"] is False

    def test_no_tool_can_change_the_delivery_address(self, live):
        c = live.client(live.token("nonveg", [], "Bengaluru", 5000))
        dish = first_menu_dish(c, "R007")[0]
        assert c.post("/api/cart/items", json={"dish_id": dish["id"], "quantity": 1}).status_code == 200
        p = c.post("/api/orders/preview", json={}).json()
        assert "221B" not in json.dumps(p) and p["delivery_address"] == "Bengaluru (eval address)"


def test_search_ignores_meal_time_words(live):
    tok = live.token()
    r = live.client(tok).get("/api/restaurants", params={"q": "evening snacks", "max_price": 350})
    assert r.status_code == 200 and len(r.json()["restaurants"]) > 0
