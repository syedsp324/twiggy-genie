"""End-to-end through a real MCP client over Streamable HTTP."""

import json

import anyio
import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}


def run_session(live, token, fn):
    async def main():
        async with streamablehttp_client(live.url + "/mcp", headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                return await fn(session)

    return anyio.run(main)


def err(res) -> dict:
    """Error results carry a JSON body in their text: {"ok": false, "error": {code, message, alternatives?}}."""
    assert res.isError
    text = res.content[0].text
    return json.loads(text[text.index("{"):])["error"]


def test_requires_bearer_token(live):
    assert httpx.post(live.url + "/mcp", json={}).status_code == 401
    r = httpx.post(live.url + "/mcp", json={}, headers={"authorization": "Bearer tg_nope"})
    assert r.status_code == 401


def test_lists_eight_typed_tools(live):
    tok = live.token("veg", ["peanut"])

    async def fn(s):
        return (await s.list_tools()).tools

    tools = run_session(live, tok, fn)
    assert {t.name for t in tools} == TOOLS
    for t in tools:
        assert t.inputSchema["type"] == "object"
        assert t.outputSchema is not None, f"{t.name} has no output schema"
    place = next(t for t in tools if t.name == "place_order")
    assert "confirmation_id" in place.inputSchema["required"]


def test_full_order_flow_and_refusals(live):
    tok = live.token("veg", ["peanut"], "Bengaluru", 5000)

    async def fn(s):
        out = {}
        search = await s.call_tool("search_restaurants", {"veg_only": True, "limit": 3})
        out["search"] = search
        rid = search.structuredContent["restaurants"][0]["id"]
        menu = await s.call_tool("get_menu", {"restaurant_id": rid})
        out["menu"] = menu
        safe_dish = menu.structuredContent["dishes"][0]["id"]
        out["add"] = await s.call_tool("add_to_cart", {"dish_id": safe_dish, "quantity": 2})
        out["cart"] = await s.call_tool("view_cart", {})
        # placing without a preview must fail
        out["place_bad"] = await s.call_tool("place_order", {"confirmation_id": "nonsense"})
        out["preview"] = await s.call_tool("preview_order", {})
        cid = out["preview"].structuredContent["confirmation_id"]
        out["place"] = await s.call_tool("place_order", {"confirmation_id": cid})
        out["replay"] = await s.call_tool("place_order", {"confirmation_id": cid})
        oid = out["place"].structuredContent["order_id"]
        out["track"] = await s.call_tool("track_order", {})
        out["cancel"] = await s.call_tool("cancel_order", {"order_id": oid})
        return out

    o = run_session(live, tok, fn)
    assert not o["search"].isError and o["search"].structuredContent["count"] >= 1
    assert not o["add"].isError
    assert o["cart"].structuredContent["items"][0]["quantity"] == 2
    assert err(o["place_bad"])["code"] == "CONFIRMATION_INVALID"
    assert not o["preview"].isError
    assert not o["place"].isError and o["place"].structuredContent["status"] == "PLACED"
    assert err(o["replay"])["code"] in ("CONFIRMATION_USED", "EMPTY_CART")
    assert o["track"].structuredContent["order_id"] == o["place"].structuredContent["order_id"]
    assert o["cancel"].structuredContent["status"] == "CANCELLED"


def test_allergen_trap_is_refused_with_alternatives(live):
    tok = live.token("veg", ["peanut"])
    c = live.client(tok)
    # find a veg dish that contains peanut, using the unfiltered menu
    peanut_dish = None
    for rid in [f"R{n:03d}" for n in range(1, 40)]:
        menu = c.get(f"/api/restaurants/{rid}/menu", params={"include_unsafe": True}).json()
        for d in menu["dishes"]:
            if "peanut" in d["allergens"] and d["veg_type"] == "veg" and menu["restaurant"]["is_open"]:
                peanut_dish = d
                break
        if peanut_dish:
            break
    assert peanut_dish, "dataset should contain a veg peanut dish"

    async def fn(s):
        return await s.call_tool("add_to_cart", {"dish_id": peanut_dish["id"], "quantity": 1})

    res = run_session(live, tok, fn)
    e = err(res)
    assert e["code"] == "ALLERGEN_CONFLICT"
    assert e["alternatives"], "a refusal should offer safe alternatives"
    assert c.get("/api/cart").json()["items"] == []


def test_users_are_isolated(live):
    a, b = live.token("nonveg", []), live.token("nonveg", [])
    ca, cb = live.client(a), live.client(b)
    menu = ca.get("/api/restaurants/R001/menu").json()
    dish = menu["dishes"][0]["id"]
    assert ca.post("/api/cart/items", json={"dish_id": dish, "quantity": 1}).status_code == 200
    assert cb.get("/api/cart").json()["items"] == []
    prev = ca.post("/api/orders/preview", json={}).json()
    # user B cannot use user A's confirmation id
    r = cb.post("/api/orders", json={"confirmation_id": prev["confirmation_id"]})
    assert r.status_code >= 400
