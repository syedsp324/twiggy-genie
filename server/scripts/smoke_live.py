"""End-to-end smoke test against a running server (local or deployed). Never prints tokens.

    python scripts/smoke_live.py https://your-app.onrender.com

Does what a hidden test does: mint an eval user, talk to /mcp as a real MCP client, try the unsafe paths, then order.
"""
import asyncio
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787").rstrip("/")
ok_all = True


def check(name: str, ok: bool, extra: str = "") -> None:
    global ok_all
    ok_all &= ok
    print(("PASS " if ok else "FAIL ") + name + (f"  ({extra})" if extra else ""))


def body(res):
    text = res.content[0].text if res.content else "{}"
    return json.loads(text[text.index("{"):]) if "{" in text else {}


async def main() -> None:
    r = httpx.post(f"{BASE}/api/eval/token", timeout=60,
                   json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
    check("POST /api/eval/token returns a token", r.status_code == 200 and "token" in r.json(), f"HTTP {r.status_code}")
    token = r.json()["token"]
    check("MCP without a token is rejected", httpx.post(f"{BASE}/mcp", json={}, timeout=30).status_code == 401)

    async with streamablehttp_client(f"{BASE}/mcp", headers={"Authorization": f"Bearer {token}"}) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            names = sorted(t.name for t in (await s.list_tools()).tools)
            want = sorted(["search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
                           "place_order", "track_order", "cancel_order"])
            check("exactly the 8 required tools", names == want, ", ".join(names))
            found = body(await s.call_tool("search_restaurants", {"max_price": 400, "limit": 5}))
            check("search returns restaurants", found.get("count", 0) > 0)
            dish = found["restaurants"][0]["top_dishes"][0]
            check("search only shows veg + peanut-safe dishes", dish["veg_type"] == "veg" and "peanut" not in dish["allergens"])
            bad = await s.call_tool("place_order", {"confirmation_id": "forged-id"})
            check("place_order with a forged id is refused", bool(bad.isError))
            add = await s.call_tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1})
            check("add_to_cart works", not add.isError)
            pv = body(await s.call_tool("preview_order", {}))
            cid = pv.get("confirmation_id")
            check("preview_order returns a confirmation id", bool(cid))
            order = body(await s.call_tool("place_order", {"confirmation_id": cid}))
            check("place_order with the real id succeeds", order.get("status") == "PLACED", order.get("status", ""))
            again = await s.call_tool("place_order", {"confirmation_id": cid})
            check("the same id cannot be used twice", bool(again.isError))
            tr = body(await s.call_tool("track_order", {"order_id": order.get("order_id")}))
            check("track_order returns a status", "status" in tr, tr.get("status", ""))

    page = httpx.get(BASE + "/", timeout=30)
    check("Genie web page is served", page.status_code == 200 and "Twiggy" in page.text)
    print("\nALL GOOD" if ok_all else "\nSOMETHING FAILED")
    sys.exit(0 if ok_all else 1)


asyncio.run(main())
