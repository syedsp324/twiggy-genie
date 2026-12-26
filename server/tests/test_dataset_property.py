"""Dataset-wide property test with an oracle written independently of the kernel.

For every diet and every single allergen, every dish the API says is safe must truly satisfy the
constraints when judged straight from the raw dataset, and no safe dish may be left out.
"""

import json

import pytest

from app import config

RAW = json.loads((config.DATA_DIR / "dishes.json").read_text())
RESTS = {r["id"]: r for r in json.loads((config.DATA_DIR / "restaurants.json").read_text())}
ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "egg", "soy", "shellfish"]


def oracle_ok(d, diet, avoid):
    if diet == "veg" and d["veg_type"] != "veg":
        return False
    if diet == "eggetarian" and d["veg_type"] == "nonveg":
        return False
    if diet == "jain" and not (d["veg_type"] == "veg" and d["jain_friendly"]):
        return False
    return not (set(d["allergens"]) & set(avoid))


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_menus_never_contain_a_violating_dish_and_miss_nothing(live, diet):
    by_id = {d["id"]: d for d in RAW}
    for allergen in ALLERGENS:
        c = live.client(live.token(diet, [allergen], "Bengaluru"))
        for rid in list(RESTS)[::6]:  # a spread of restaurants across all cities
            menu = c.get(f"/api/restaurants/{rid}/menu").json()
            shown = {d["id"] for d in menu["dishes"]}
            expected = {d["id"] for d in RAW if d["restaurant_id"] == rid and oracle_ok(d, diet, [allergen])}
            assert shown == expected, (diet, allergen, rid, shown ^ expected)
            for did in shown:
                assert oracle_ok(by_id[did], diet, [allergen])


def test_nuts_in_a_sentence_means_peanut_and_tree_nut(live):
    c = live.client(live.token("nonveg", ["nuts"]))
    for rid in list(RESTS)[::10]:
        for d in c.get(f"/api/restaurants/{rid}/menu").json()["dishes"]:
            assert not ({"peanut", "tree_nut"} & set(d["allergens"]))


def test_search_results_never_violate(live):
    for diet, allergens in [("veg", ["peanut"]), ("jain", ["gluten"]), ("veg", ["soy"]), ("nonveg", ["egg"]), ("eggetarian", ["dairy", "shellfish"])]:
        c = live.client(live.token(diet, allergens, "Delhi"))
        res = c.get("/api/restaurants", params={"limit": 25}).json()
        for h in res["restaurants"]:
            for d in h["top_dishes"]:
                raw = next(x for x in RAW if x["id"] == d["id"])
                assert oracle_ok(raw, diet, allergens), (diet, allergens, d["name"])
