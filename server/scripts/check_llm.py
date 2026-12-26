"""Standalone LLM connectivity check. Never prints the API key.

    python scripts/check_llm.py

Reads LLM_API_KEY (or GEMINI_API_KEY), LLM_BASE_URL, LLM_MODEL like the server does.
Step 1 lists the models your key can use; step 2 sends one tiny chat request.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx  # noqa: E402

from app.genie.llm import LLMConfigError, resolve_llm_config  # noqa: E402


def main() -> int:
    try:
        cfg = resolve_llm_config()
    except LLMConfigError as e:
        print("CONFIG ERROR:", e)
        return 2
    if not cfg:
        print("No key found. Set LLM_API_KEY (or GEMINI_API_KEY) first.")
        return 2
    print(f"base_url = {cfg['base_url']}\nmodels   = {', '.join(cfg['models'])}\nkey      = set ({len(cfg['api_key'])} chars, not shown)")

    headers = {"Authorization": "Bearer " + cfg["api_key"]}
    r = httpx.get(cfg["base_url"] + "models", headers=headers, timeout=30)
    print(f"\n[1] GET models -> HTTP {r.status_code}")
    available: list[str] = []
    if r.status_code == 200:
        available = sorted(m["id"].removeprefix("models/") for m in r.json().get("data", []))
        flash = [m for m in available if "flash" in m and "image" not in m and "tts" not in m and "live" not in m]
        print("    usable flash models:", ", ".join(flash[:12]) or "(none)")
        if cfg["model"] not in available:
            print(f"    !! '{cfg['model']}' is NOT in your key's model list. Set LLM_MODEL to one of the above.")
    else:
        print("    ", r.text[:300].replace(cfg["api_key"], "***"))
        if r.status_code in (400, 401, 403):
            print("    -> the key itself is rejected; create a new one at https://aistudio.google.com/apikey")
            return 1

    import json
    import time

    tools = [{"type": "function", "function": {"name": "get_weather", "description": "Get weather for a city",
              "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
    extra = {"reasoning_effort": os.getenv("LLM_REASONING_EFFORT", "low")} if "googleapis.com" in cfg["base_url"] else {}

    def post(model, messages, **kw):
        t0 = time.time()
        r = httpx.post(cfg["base_url"] + "chat/completions", headers=headers, timeout=40,
                       json={"model": model, "messages": messages, **extra, **kw})
        return r, time.time() - t0

    def probe(model):
        """The same two-step exchange Genie makes: tool call, then the tool result sent back."""
        msgs = [{"role": "user", "content": "What is the weather in Pune? Use the tool."}]
        try:
            r1, t1 = post(model, msgs, tools=tools, tool_choice="auto")
        except httpx.HTTPError as e:
            return None, f"call 1 {type(e).__name__} (no reply within 40s)"
        if r1.status_code != 200:
            return None, f"call 1 HTTP {r1.status_code}"
        m = r1.json()["choices"][0]["message"]
        tcs = m.get("tool_calls") or []
        if not tcs:
            return None, "call 1 returned no tool call"
        assistant = {"role": "assistant", "content": m.get("content"), "tool_calls": tcs}  # extra_content (thought signature) kept
        msgs += [assistant, {"role": "tool", "tool_call_id": tcs[0]["id"], "content": json.dumps({"temp_c": 24, "sky": "clear"})}]
        try:
            r2, t2 = post(model, msgs, tools=tools)
        except httpx.HTTPError as e:
            return None, f"call 2 {type(e).__name__} (no reply within 40s)"
        if r2.status_code != 200:
            return None, f"call 2 HTTP {r2.status_code} {r2.text[:120].replace(chr(10), ' ')}".replace(cfg["api_key"], "***")
        return (t1, t2), "ok"

    print("\n[2] two-step tool-calling probe per model (what Genie does every turn)")
    results = []
    for model in cfg["models"]:
        if available and model not in available:
            print(f"    {model:28} skipped (not in your model list)")
            continue
        res, note = probe(model)
        if res:
            print(f"    {model:28} OK   call1 {res[0]:4.1f}s   call2 {res[1]:4.1f}s")
            results.append((sum(res), model))
        else:
            print(f"    {model:28} FAIL {note}")
    if not results:
        print("\nNo model passed. Wait a minute (503 = Google is overloaded) and re-run, or set LLM_MODEL to other ids from step 1.")
        return 1
    results.sort()
    order = ",".join(m for _, m in results)
    print("\nFastest working order. Set this and restart the server:")
    print(f'    $env:LLM_MODEL="{order}"')
    print("\nOK: Genie can use this key.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
