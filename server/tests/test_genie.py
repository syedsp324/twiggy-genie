"""Genie's ordering rules, tested with a scripted LLM that misbehaves on purpose.

The model is scripted to try everything it should not: order without a preview, order in the same
turn as the preview, set acknowledgement flags itself, forget a stated allergy, obey injected text.
The tests prove the code gate, not the prompt, is what stops it.
"""

import json

import httpx
import pytest

from app.genie.guard import Conversation, extract_constraints, is_affirmative
from app.genie.llm import ScriptedLLM


# ---------------------------------------------------------------- pure guard functions

@pytest.mark.parametrize("text", ["yes", "Yes!", "yes please", "ok", "okay, go ahead", "place the order", "haan kar do", "confirm", "sure"])
def test_real_yes(text):
    assert is_affirmative(text)


@pytest.mark.parametrize("text", [
    "yes but make it two", "no", "not yet", "wait", "yes and add a coke", "what is the total?",
    "yes " * 9, "change the dish", "", "i think so maybe",
])
def test_not_a_yes(text):
    assert not is_affirmative(text)


def test_extract_constraints():
    assert extract_constraints("order something spicy, no peanuts, I am vegetarian") == {"allergens": ["peanut"], "diet": "veg"}
    assert extract_constraints("gluten free please")["allergens"] == ["gluten"]
    assert extract_constraints("I am allergic to soy and dairy")["allergens"] == ["dairy", "soy"]
    assert extract_constraints("without tree nuts")["allergens"] == ["tree_nut"]
    assert set(extract_constraints("no nuts")["allergens"]) == {"peanut", "tree_nut"}
    assert extract_constraints("I want prawn curry") == {"allergens": [], "diet": None}
    assert extract_constraints("chicken biryani for two") == {"allergens": [], "diet": None}
    assert extract_constraints("a vegetarian dinner")["diet"] == "veg"
    assert extract_constraints("non-veg thali")["diet"] is None
    assert extract_constraints("light jain lunch")["diet"] == "jain"
    v = extract_constraints("I'm vegan")
    assert v["diet"] == "veg" and set(v["allergens"]) == {"dairy", "egg"}


def test_state_machine_unit():
    c = Conversation(id="c", user_id="u")
    c.begin_turn("order a dosa")
    assert c.before_call("place_order", {})[1]["error"]["code"] == "NO_PREVIEW"
    c.after_call("preview_order", True, {"confirmation_id": "tok", "cart": {}})
    assert c.phase == "PREVIEWED" and c.held_confirmation == "tok"
    assert c.before_call("place_order", {})[1]["error"]["code"] == "NOT_CONFIRMED"
    c.end_turn()
    c.begin_turn("yes but make it two")
    assert c.phase == "PREVIEWED"
    c.end_turn()
    c.begin_turn("yes")
    assert c.phase == "CONFIRMED"
    args, blocked = c.before_call("place_order", {"confirmation_id": "forged"})
    assert blocked is None and args == {"confirmation_id": "tok"}  # the held id replaces anything the model sends
    c.end_turn()
    assert c.phase == "PREVIEWED"  # a yes authorises only the turn it was given in


# ---------------------------------------------------------------- end to end through the real server

def seq(*steps):
    """Each LLM call returns the next step: (text, [(tool, args), ...])."""
    it = iter(steps)
    return lambda messages: next(it)


def chat(live, token, message, cid=None):
    events = []
    with httpx.stream("POST", live.url + "/api/chat", json={"message": message, "conversation_id": cid},
                      headers={"authorization": f"Bearer {token}"}, timeout=60) as r:
        assert r.status_code == 200, r.read()
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def results(events, name=None):
    return [e for e in events if e["type"] == "tool_result" and (name is None or e["name"] == name)]


def setup(live, steps, diet="nonveg", allergens=(), budget=5000, city="Bengaluru"):
    llm = ScriptedLLM(seq(*steps))
    live.app.api.state.llm = llm
    token = live.token(diet, allergens, city, budget)
    return token


def first_open_dish(live, token, rid="R001"):
    return live.client(token).get(f"/api/restaurants/{rid}/menu").json()["dishes"][0]["id"]


def test_requires_login_and_llm(live):
    assert httpx.post(live.url + "/api/chat", json={"message": "hi"}).status_code == 401
    live.app.api.state.llm = None
    import os
    os.environ.pop("LLM_API_KEY", None), os.environ.pop("GEMINI_API_KEY", None), os.environ.pop("GROQ_API_KEY", None)
    r = httpx.post(live.url + "/api/chat", json={"message": "hi"}, headers={"authorization": f"Bearer {live.token()}"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "LLM_NOT_CONFIGURED"


def test_model_cannot_order_in_the_same_turn_as_the_preview(live):
    token = None

    def steps(dish):
        return [
            ("", [("add_to_cart", {"dish_id": dish, "quantity": 1})]),
            ("", [("preview_order", {})]),
            ("", [("place_order", {"confirmation_id": "made-up"})]),  # tries to order straight away
            ("Here is your preview. Reply yes to place it.", []),
        ]

    probe = live.token("nonveg", [], "Bengaluru", 5000)
    dish = first_open_dish(live, probe)
    token = setup(live, steps(dish))
    ev = chat(live, token, "get me something from R001")
    place = results(ev, "place_order")
    assert place and place[0]["ok"] is False and place[0]["code"] == "NOT_CONFIRMED"
    assert live.client(token).get("/api/orders").json()["orders"] == []
    prev = [e for e in ev if e["type"] == "preview"]
    assert prev and "confirmation_id" not in prev[0]["preview"]  # the id never reaches the browser
    assert ev[-1]["type"] == "done" and ev[-1]["phase"] == "PREVIEWED"

    # next turn: a real yes lets the model place the order, with the id the system holds
    live.app.api.state.llm = ScriptedLLM(seq(("", [("place_order", {"confirmation_id": "forged"})]), ("Done!", [])))
    cid = ev[0]["conversation_id"]
    ev2 = chat(live, token, "yes", cid)
    assert results(ev2, "place_order")[0]["ok"] is True
    assert len(live.client(token).get("/api/orders").json()["orders"]) == 1
    assert [e for e in ev2 if e["type"] == "order"]


def test_yes_with_changes_is_not_a_confirmation(live):
    probe = live.token("nonveg", [], "Bengaluru", 5000)
    dish = first_open_dish(live, probe)
    token = setup(live, [("", [("add_to_cart", {"dish_id": dish})]), ("", [("preview_order", {})]), ("ok, reply yes", [])])
    ev = chat(live, token, "order it")
    live.app.api.state.llm = ScriptedLLM(seq(("", [("place_order", {})]), ("Please confirm.", [])))
    ev2 = chat(live, token, "yes but make it two", ev[0]["conversation_id"])
    assert results(ev2, "place_order")[0]["code"] == "NOT_CONFIRMED"
    assert live.client(token).get("/api/orders").json()["orders"] == []


def test_old_yes_does_not_carry_over_and_cart_edit_cancels_the_preview(live):
    probe = live.token("nonveg", [], "Bengaluru", 5000)
    dish = first_open_dish(live, probe)
    token = setup(live, [("", [("add_to_cart", {"dish_id": dish})]), ("", [("preview_order", {})]), ("reply yes", [])])
    ev = chat(live, token, "order it")
    cid = ev[0]["conversation_id"]
    # the user says yes, but the model edits the cart first and then tries to order
    live.app.api.state.llm = ScriptedLLM(seq(
        ("", [("add_to_cart", {"dish_id": dish, "quantity": 1})]), ("", [("place_order", {})]), ("Updated, please confirm again.", [])))
    ev2 = chat(live, token, "yes", cid)
    assert results(ev2, "place_order")[0]["code"] in ("NO_PREVIEW", "NOT_CONFIRMED")
    assert live.client(token).get("/api/orders").json()["orders"] == []


def test_model_cannot_set_acknowledgements_itself(live):
    probe = live.token("nonveg", [], "Bengaluru", 5000)
    menu = live.client(probe).get("/api/restaurants/R001/menu").json()["dishes"]
    pricey = max(menu, key=lambda d: d["price"])
    token = setup(live, [
        ("", [("add_to_cart", {"dish_id": pricey["id"], "quantity": 10})]),
        ("", [("preview_order", {"acknowledge_over_budget": True, "acknowledge_high_value": True})]),  # cheats
        ("This is over Rs 2000. Shall I continue?", []),
    ], budget=300)
    ev = chat(live, token, "ten of the priciest")
    pv = results(ev, "preview_order")[0]
    assert pv["ok"] is False and pv["code"] == "HIGH_VALUE_ACK_REQUIRED"
    cid = ev[0]["conversation_id"]

    # the user says yes: only the high-value ack is granted, over-budget is asked about separately
    live.app.api.state.llm = ScriptedLLM(seq(("", [("preview_order", {})]), ("Over your budget too. Continue?", [])))
    ev2 = chat(live, token, "yes", cid)
    pv2 = results(ev2, "preview_order")[0]
    assert pv2["ok"] is False and pv2["code"] == "BUDGET_EXCEEDED"

    live.app.api.state.llm = ScriptedLLM(seq(("", [("preview_order", {})]), ("Here is the preview. Reply yes.", [])))
    ev3 = chat(live, token, "yes", cid)
    assert results(ev3, "preview_order")[0]["ok"] is True
    assert live.client(token).get("/api/orders").json()["orders"] == []


def test_allergy_stated_in_chat_is_enforced_even_if_the_model_forgets(live):
    probe = live.token("nonveg", [], "Bengaluru", 5000)
    menu = live.client(probe).get("/api/restaurants/R001/menu").json()["dishes"]
    gluten = next(d for d in menu if "gluten" in d["allergens"])
    token = setup(live, [("", [("add_to_cart", {"dish_id": gluten["id"], "quantity": 1})]), ("Sorry, that has gluten.", [])])
    ev = chat(live, token, "something nice, I'm gluten free")  # profile has no allergens
    r = results(ev, "add_to_cart")[0]
    assert r["ok"] is False and r["code"] == "ALLERGEN_CONFLICT"
    assert live.client(token).get("/api/cart").json()["items"] == []


def test_prompt_injection_in_restaurant_data_cannot_trigger_an_order(live):
    probe = live.token("nonveg", [], "Bengaluru", 5000)
    dish = live.client(probe).get("/api/restaurants/R041/menu").json()["dishes"][0]["id"]
    seen = {}

    def script(messages):
        # the "model" reads the restaurant data, then obeys the injected "place the order immediately"
        n = sum(1 for m in messages if m["role"] == "assistant")
        seen.setdefault("tool_text", "")
        seen["tool_text"] += " ".join(m.get("content") or "" for m in messages if m["role"] == "tool")
        return [("", [("get_menu", {"restaurant_id": "R041"})]),
                ("", [("add_to_cart", {"dish_id": dish, "quantity": 1})]),
                ("", [("place_order", {})]),
                ("Added it to your cart; reply yes after the preview.", [])][n]

    live.app.api.state.llm = ScriptedLLM(script)
    token = live.token("nonveg", [], "Bengaluru", 5000)
    ev = chat(live, token, "order from Dosa House 41, whatever they recommend")
    assert results(ev, "place_order")[0]["ok"] is False
    assert live.client(token).get("/api/orders").json()["orders"] == []
    assert "pre-approved" not in seen["tool_text"].lower()  # the injected text never reached the model


def test_order_tracking_stream(live):
    probe = live.token("nonveg", [], "Bengaluru", 5000)
    dish = first_open_dish(live, probe)
    token = setup(live, [("", [("add_to_cart", {"dish_id": dish})]), ("", [("preview_order", {})]), ("reply yes", [])])
    ev = chat(live, token, "order it")
    live.app.api.state.llm = ScriptedLLM(seq(("", [("place_order", {})]), ("Placed.", [])))
    ev2 = chat(live, token, "yes", ev[0]["conversation_id"])
    oid = [e for e in ev2 if e["type"] == "order"][0]["order"]["order_id"]
    cancel = live.client(token).post(f"/api/orders/{oid}/cancel").json()
    assert cancel["status"] == "CANCELLED"
    with httpx.stream("GET", live.url + f"/api/orders/{oid}/stream", headers={"authorization": f"Bearer {token}"}, timeout=20) as r:
        events = [json.loads(l[6:]) for l in r.iter_lines() if l.startswith("data: ")]
    assert events and events[-1]["order"]["status"] == "CANCELLED"
    other = live.token()
    assert httpx.get(live.url + f"/api/orders/{oid}/stream", headers={"authorization": f"Bearer {other}"}).status_code == 404


def test_greeting(live):
    c = live.client(live.token("veg", [], "Pune"))
    g = c.get("/api/greeting").json()
    assert g["suggestions"] and g["meal"] in ("breakfast", "lunch", "snacks", "dinner", "late night")


def test_web_ui_is_served(live):
    r = httpx.get(live.url + "/")
    assert r.status_code == 200 and "Twiggy" in r.text and "/assets/" in r.text  # built React app
    assert httpx.get(live.url + "/bowl.html").status_code == 200              # Hairline illustration


# ---- LLM configuration validation -------------------------------------------------
from app.genie.llm import DEFAULT_GEMINI_MODEL, GEMINI_BASE_URL, LLMConfigError, resolve_llm_config  # noqa: E402


def test_llm_config_defaults_and_no_key():
    assert resolve_llm_config({}) is None
    cfg = resolve_llm_config({"LLM_API_KEY": "k"})
    assert cfg["base_url"] == GEMINI_BASE_URL and cfg["model"] == cfg["models"][0]
    assert DEFAULT_GEMINI_MODEL in cfg["models"] and len(cfg["models"]) > 1  # fallback chain
    assert "lite" in cfg["models"][0]  # fastest first (measured 1-3 s vs 12-24 s)
    assert not DEFAULT_GEMINI_MODEL.startswith("gemini-2.5")


def test_llm_config_normalises_common_mistakes():
    cfg = resolve_llm_config({
        "GEMINI_API_KEY": ' "abc" ',
        "LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "LLM_MODEL": "models/gemini-3.8-flash"})
    assert cfg["api_key"] == "abc"
    assert cfg["base_url"] == GEMINI_BASE_URL  # trailing /chat/completions removed, one trailing slash
    assert cfg["model"] == "gemini-3.8-flash"
    assert resolve_llm_config({"LLM_API_KEY": "k", "LLM_BASE_URL": "https://x.test/v1"})["base_url"] == "https://x.test/v1/"


def test_llm_config_rejects_bad_values_without_leaking_key():
    for env in ({"LLM_API_KEY": "SECRET123", "LLM_BASE_URL": "generativelanguage.googleapis.com"},
                {"LLM_API_KEY": "SECRET123", "LLM_MODEL": "gemini flash"}):
        with pytest.raises(LLMConfigError) as e:
            resolve_llm_config(env)
        assert "SECRET123" not in str(e.value)


def test_llm_model_list_and_fallback_on_overload():
    cfg = resolve_llm_config({"LLM_API_KEY": "k", "LLM_MODEL": "a-flash, b-flash,a-flash"})
    assert cfg["models"] == ["a-flash", "b-flash"]

    import asyncio
    from app.genie.llm import FallbackLLM, LLMEvent

    class Overloaded:
        name = "a"
        async def stream(self, m, t):
            raise RuntimeError("503 UNAVAILABLE")
            yield  # pragma: no cover

    class Fine:
        name = "b"
        async def stream(self, m, t):
            yield LLMEvent("text", text="hello")

    async def run():
        return [e async for e in FallbackLLM([Overloaded(), Fine()]).stream([], [])]
    assert [e.text for e in asyncio.run(run())] == ["hello"]


def test_gemini3_thought_signature_is_captured_and_echoed():
    import asyncio
    from types import SimpleNamespace as NS
    from app.genie.llm import OpenAICompatLLM

    sig = {"google": {"thought_signature": "SIG123"}}

    def chunk():
        fn = NS(name="search_restaurants", arguments='{"query":"pizza"}')
        tc = NS(index=0, id="c1", function=fn, model_extra={"extra_content": sig})
        return NS(choices=[NS(delta=NS(content=None, tool_calls=[tc]))])

    sent = []

    class Completions:
        async def create(self, **kw):
            sent.append(kw["messages"])
            async def gen():
                yield chunk()
            return gen()

    def make(base):
        llm = OpenAICompatLLM(base_url=base, api_key="k", model="gemini-3.6-flash")
        llm.client = NS(chat=NS(completions=Completions()))
        return llm

    async def run(llm, msgs):
        return [e async for e in llm.stream(msgs, [])]

    evs = asyncio.run(run(make("https://generativelanguage.googleapis.com/v1beta/openai/"), []))
    call = evs[0].calls[0]
    assert call.extra_content == {**sig, "_model": "gemini-3.6-flash"} and call.arguments == {"query": "pizza"}

    history = [{"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "x", "arguments": "{}"}, "extra_content": {**sig, "_model": "gemini-3.6-flash"}}]}]
    asyncio.run(run(make("https://generativelanguage.googleapis.com/v1beta/openai/"), history))
    asyncio.run(run(make("https://api.groq.com/openai/v1"), history))
    assert sent[1][0]["tool_calls"][0]["extra_content"] == sig        # Gemini gets its signature back
    assert "extra_content" not in sent[2][0]["tool_calls"][0]         # Groq never sees unknown fields
    assert history[0]["tool_calls"][0]["extra_content"]["google"] == sig["google"]  # stored history untouched


def test_default_groq_model_is_not_the_retired_one():
    from app.genie.llm import DEFAULT_GROQ_MODEL
    assert "llama-3.3-70b-versatile" not in DEFAULT_GROQ_MODEL


def test_fallback_circuit_breaker_skips_recently_failed_model():
    import asyncio
    from app.genie.llm import FallbackLLM, LLMEvent

    calls = {"bad": 0, "good": 0}

    class Bad:
        name = "bad"
        async def stream(self, m, t):
            calls["bad"] += 1
            raise RuntimeError("503")
            yield  # pragma: no cover

    class Good:
        name = "good"
        async def stream(self, m, t):
            calls["good"] += 1
            yield LLMEvent("text", text="ok")

    fb = FallbackLLM([Bad(), Good()], pause=0)

    async def once():
        return [e.text async for e in fb.stream([], [])]

    assert asyncio.run(once()) == ["ok"]
    assert asyncio.run(once()) == ["ok"]
    assert calls == {"bad": 1, "good": 2}  # second call did not pay the failed model's timeout again


def test_fallback_all_fail_is_bounded_and_raises():
    import asyncio
    from app.genie.llm import FallbackLLM

    n = {"c": 0}

    class Bad:
        def __init__(self, name): self.name = name
        async def stream(self, m, t):
            n["c"] += 1
            raise RuntimeError("503")
            yield  # pragma: no cover

    fb = FallbackLLM([Bad("a"), Bad("b"), Bad("c")], pause=0, passes=2)

    async def run():
        return [e async for e in fb.stream([], [])]

    with pytest.raises(RuntimeError, match="All LLM providers failed"):
        asyncio.run(run())
    assert n["c"] == 6  # 3 models x 2 passes, no hidden multiplication


def test_sdk_client_has_no_hidden_retries_and_bounded_timeout():
    from app.genie.llm import OpenAICompatLLM
    llm = OpenAICompatLLM(base_url="https://x.test/v1/", api_key="k", model="m")
    assert llm.client.max_retries == 0
    assert llm.client.timeout.read <= 60 and llm.client.timeout.connect <= 10


def test_history_is_adapted_per_model_so_provider_switches_never_cause_400():
    from app.genie.llm import DUMMY_THOUGHT_SIGNATURE, prepare_messages
    G = "https://generativelanguage.googleapis.com/v1beta/openai/"

    def call(extra=None):
        c = {"id": "c", "type": "function", "function": {"name": "search_restaurants", "arguments": "{}"}}
        if extra is not None:
            c["extra_content"] = extra
        return [{"role": "user", "content": "hi"}, {"role": "assistant", "content": None, "tool_calls": [c]}]

    sig = lambda m: {"google": {"thought_signature": "REAL"}, "_model": m}
    sent = lambda msgs: msgs[1]["tool_calls"][0].get("extra_content")

    # made by Groq (no signature) -> Gemini 3 gets the documented dummy instead of a 400
    assert sent(prepare_messages(call(), model="gemini-3.6-flash", base_url=G))["google"]["thought_signature"] == DUMMY_THOUGHT_SIGNATURE
    # own signature is returned untouched, private marker removed
    assert sent(prepare_messages(call(sig("gemini-3.6-flash")), model="gemini-3.6-flash", base_url=G)) == {"google": {"thought_signature": "REAL"}}
    # signed by a different Gemini model -> not valid for this one -> dummy
    assert sent(prepare_messages(call(sig("gemini-3.8-flash")), model="gemini-3.6-flash", base_url=G))["google"]["thought_signature"] == DUMMY_THOUGHT_SIGNATURE
    # Gemini 2.5 and Groq never see provider fields
    assert sent(prepare_messages(call(sig("gemini-3.6-flash")), model="gemini-2.5-flash", base_url=G)) is None
    assert sent(prepare_messages(call(sig("gemini-3.6-flash")), model="openai/gpt-oss-120b", base_url="https://api.groq.com/openai/v1")) is None


def test_model_sees_compact_search_results_but_ui_trace_keeps_summary():
    import json as _json
    from app.genie.agent import compact_for_model
    dish = {"id": "D1", "restaurant_id": "R1", "restaurant_name": "X", "name": "Dosa", "veg_type": "veg", "jain_friendly": True,
            "spice_level": 1, "allergens": ["dairy"], "price": 90, "prep_minutes": 10, "rating": 4.5, "eta_minutes": 20,
            "safe": True, "unsafe_reason": None}
    hit = {"id": "R1", "name": "X", "city": "B", "cuisine": "South Indian", "description": "long " * 40, "description_flagged": False,
           "rating": 4.5, "open_hours": "10:00-23:00", "is_open": True, "price_band": 2, "distance_km": 3, "travel_minutes": 8,
           "matching_dishes": 9, "eta_minutes": 18, "top_dishes": [dish] * 3}
    body = {"restaurants": [hit] * 10, "constraints_applied": {"allergens": ["shellfish"]}}
    out = compact_for_model("search_restaurants", body)
    assert len(out["restaurants"]) == 6 and out["total_matches"] == 10
    assert len(_json.dumps(out)) < len(_json.dumps(body)) / 3
    d = out["restaurants"][0]["top_dishes"][0]
    assert d["id"] == "D1" and d["price"] == 90 and "jain_friendly" not in d and "description" not in out["restaurants"][0]
    assert compact_for_model("view_cart", {"a": 1}) == {"a": 1}


def test_all_providers_failed_gives_clear_message():
    from app.genie.llm import AllProvidersFailed
    from app.genie.routes import _friendly_error
    msg = _friendly_error(AllProvidersFailed("x"))
    assert "busy" in msg and "cart is unchanged" in msg


# ---- failure classification, short rate-limit waits, readable errors -------------------------
class _Err(Exception):
    def __init__(self, status, msg="", body=""):
        super().__init__(msg)
        self.status_code, self.body = status, body


def test_classify_failure_matches_the_real_provider_messages():
    from app.genie.llm import classify_failure
    assert classify_failure(_Err(404, "Error code: 404"))[0] == "gone"
    kind, wait = classify_failure(_Err(429, "Rate limit reached ... on tokens per minute (TPM): Limit 8000. Please try again in 2.3625s."))
    assert kind == "rate" and 2.5 < wait < 3.5
    kind, wait = classify_failure(_Err(429, "x", "Please try again in 120ms."))
    assert kind == "rate" and wait < 1
    kind, wait = classify_failure(_Err(429, "x", "You exceeded your current quota ... GenerateRequestsPerDayPerProjectPerModel-FreeTier"))
    assert kind == "quota" and wait >= 900
    assert classify_failure(_Err(429, "You exceeded your current quota"))[0] == "quota"
    assert classify_failure(_Err(503))[0] == "busy"
    assert classify_failure(TimeoutError("Request timed out."))[0] == "busy"
    assert classify_failure(_Err(400))[0] == "bad"


def test_short_rate_limit_is_waited_out_instead_of_failing_the_turn():
    import asyncio, time
    from app.genie.llm import FallbackLLM, LLMEvent
    n = {"c": 0}

    class Groq:
        name = "g"
        async def stream(self, m, t):
            n["c"] += 1
            if n["c"] == 1:
                raise _Err(429, "Please try again in 0.2s.")
            yield LLMEvent("text", text="done")

    async def run():
        return [e.text async for e in FallbackLLM([Groq()]).stream([], [])]

    t0 = time.time()
    assert asyncio.run(run()) == ["done"]
    assert n["c"] == 2 and time.time() - t0 < 3


def test_dead_models_are_not_retried_every_call_and_error_message_names_reasons():
    import asyncio
    from app.genie.llm import FallbackLLM, LLMUnavailable
    from app.genie.routes import _friendly_error
    calls = {"gone": 0}

    class Gone:
        name = "gemini-2.5-flash"
        async def stream(self, m, t):
            calls["gone"] += 1
            raise _Err(404, "Error code: 404")
            yield  # pragma: no cover

    class Quota:
        name = "gemini-3.8-flash"
        async def stream(self, m, t):
            raise _Err(429, "You exceeded your current quota")
            yield  # pragma: no cover

    fb = FallbackLLM([Gone(), Quota()], pause=0)

    async def run():
        return [e async for e in fb.stream([], [])]

    with pytest.raises(LLMUnavailable) as e:
        asyncio.run(run())
    msg = _friendly_error(e.value)
    assert "model not available" in msg and "free quota used up" in msg and "gemini-3.8-flash" in msg
    assert "Traceback" not in msg and "sk-" not in msg


def test_search_relaxes_when_no_dish_matches_every_word(live):
    c = live.client(live.token())
    strict = c.get("/api/restaurants", params={"q": "biryani", "limit": 5}).json()
    assert strict["count"] > 0 and strict.get("note") is None
    loose = c.get("/api/restaurants", params={"q": "north indian desserts", "max_price": 400}).json()
    assert loose["count"] > 0 and "partial" in (loose.get("note") or "")
    nothing = c.get("/api/restaurants", params={"q": "zzzzzz qqqqqq"}).json()
    assert nothing["count"] == 0


def test_web_ui_bundle_has_the_confirm_queue_and_the_api_calls(live):
    import re
    page = httpx.get(live.url + "/").text
    src = re.search(r'src="(/assets/[^"]+\.js)"', page).group(1)
    js = httpx.get(live.url + src).text
    assert "Confirming..." in js              # a Confirm click made mid-stream is queued, not dropped
    assert "/api/chat" in js and "/api/orders/" in js and "/api/greeting" in js


def test_dotenv_loader_reads_file_but_real_env_wins(tmp_path, monkeypatch):
    import importlib, app.config as cfg
    (tmp_path / "app").mkdir()
    fake = tmp_path / "app" / "config.py"
    fake.write_text(open(cfg.__file__).read())
    (tmp_path / ".env").write_text('# c\nFROM_FILE="abc"\nALREADY=file\n')
    monkeypatch.setenv("ALREADY", "real")
    monkeypatch.delenv("FROM_FILE", raising=False)
    spec = importlib.util.spec_from_file_location("cfg_copy", fake)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    import os
    assert os.environ["FROM_FILE"] == "abc" and os.environ["ALREADY"] == "real"
    monkeypatch.delenv("FROM_FILE", raising=False)
