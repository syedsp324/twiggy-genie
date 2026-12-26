"""Code-level ordering guard for Genie.

The model never decides these things; this module does:
- whether the user's latest message is an explicit "yes";
- which allergens / diet the user stated in chat (injected into every tool call);
- whether place_order may run (only after a preview AND a fresh yes);
- whether over-budget / over-Rs-2000 / replace-cart acknowledgements were really given.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .. import kernel

# ---------------------------------------------------------------- "is this a yes?"

_YES = {
    "yes", "y", "yeah", "yep", "yup", "yess", "yea", "confirm", "confirmed", "ok", "okay", "sure",
    "proceed", "done", "absolutely", "definitely", "correct", "right", "fine", "perfect", "ya", "yaa",
    "haan", "ha", "han", "bilkul", "kardo", "krdo", "theek", "thik", "hai",
}
_FILLER = {
    "it", "the", "order", "please", "pls", "now", "go", "ahead", "this", "that", "to", "and", "thanks",
    "thank", "you", "looks", "good", "great", "place", "do", "kar", "do", "me", "my", "its", "is", "all",
    "set", "lets", "let's", "sounds",
}


def is_affirmative(text: str) -> bool:
    """True only for a short, unconditional yes. 'yes but make it two' is not a yes."""
    tokens = re.findall(r"[a-z']+", text.lower())
    if not tokens or len(tokens) > 8:
        return False
    return all(t in _YES or t in _FILLER for t in tokens) and any(t in _YES or t in ("place", "go") for t in tokens)


# ---------------------------------------------------------------- constraints stated in chat

_TRIGGER = re.compile(
    r"(?:\bno\b|\bwithout\b|allergic to|allergy to|allergic|\bavoid(?:ing)?\b|free of|can'?t (?:have|eat)|cannot (?:have|eat)|"
    r"don'?t want|do not want|not eating|except)\s+((?:[a-z_\-]+(?:\s*(?:,|and|or|&|/)\s*|\s+)?){1,4})"
)
_FREE = re.compile(r"\b([a-z_]+)[\s-]+free\b")
_KNOWN = set(kernel.CANONICAL_ALLERGENS)


def _terms_to_allergens(words: list[str]) -> list[str]:
    found: list[str] = []
    text = re.sub(r"tree[\s_-]*nuts?", "tree_nut", " ".join(words))  # "tree nuts" is specific; plain "nuts" is not
    for w in re.findall(r"[a-z_]+", text):
        for canon in kernel.normalize_one(w):
            if canon in _KNOWN and canon not in found:
                found.append(canon)
    return found


def extract_constraints(text: str) -> dict[str, Any]:
    """Allergens and diet the user stated in this message. Conservative: only clear statements."""
    t = text.lower()
    allergens: list[str] = []
    for m in _TRIGGER.finditer(t):
        allergens += _terms_to_allergens(re.findall(r"[a-z_]+", m.group(1)))
    for m in _FREE.finditer(t):
        allergens += _terms_to_allergens([m.group(1)])
    diet: str | None = None
    if re.search(r"\bjain\b", t):
        diet = "jain"
    elif re.search(r"\bvegan\b", t):
        diet = "veg"
        allergens += ["dairy", "egg"]
    elif re.search(r"\beggetarian\b", t):
        diet = "eggetarian"
    elif re.search(r"(?<!non[\s-])(?<!non)\b(vegetarian)\b", t) or re.search(
        r"\b(i am|i'm|im|being|strictly|pure|only)\s+(a\s+)?(pure\s+)?veg\b", t
    ):
        diet = "veg"
    return {"allergens": sorted(set(allergens)), "diet": diet}


# ---------------------------------------------------------------- tool schemas shown to the model

_HIDDEN_PARAMS = {
    "search_restaurants": {"avoid_allergens", "diet"},
    "get_menu": {"avoid_allergens", "diet"},
    "add_to_cart": {"avoid_allergens", "diet"},
    "preview_order": {"acknowledge_over_budget", "acknowledge_high_value"},
    "place_order": {"confirmation_id"},
}


def _simplify(schema: Any) -> Any:
    """Make a pydantic JSON schema friendly to every LLM provider (no anyOf-null, titles, defaults)."""
    if isinstance(schema, list):
        return [_simplify(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    if "anyOf" in schema:
        options = [o for o in schema["anyOf"] if o.get("type") != "null"]
        if len(options) == 1:
            merged = {**{k: v for k, v in schema.items() if k != "anyOf"}, **options[0]}
            return _simplify(merged)
    out = {}
    for k, v in schema.items():
        if k in ("title", "default", "additionalProperties", "$defs"):
            continue
        out[k] = _simplify(v)
    return out


def openai_tools(mcp_tools: list[Any]) -> list[dict]:
    tools = []
    for t in mcp_tools:
        schema = _simplify(json.loads(json.dumps(t.inputSchema)))
        hidden = _HIDDEN_PARAMS.get(t.name, set())
        props = {k: v for k, v in (schema.get("properties") or {}).items() if k not in hidden}
        schema["properties"] = props
        schema["required"] = [r for r in schema.get("required", []) if r in props]
        tools.append({"type": "function", "function": {"name": t.name, "description": t.description or "", "parameters": schema}})
    return tools


# ---------------------------------------------------------------- conversation state and the gate

PHASES = ("BROWSING", "CART_BUILDING", "PREVIEWED", "CONFIRMED", "ORDERED")


@dataclass
class Conversation:
    id: str
    user_id: str
    messages: list[dict] = field(default_factory=list)
    phase: str = "BROWSING"
    held_confirmation: str | None = None
    last_preview: dict | None = None
    constraints: dict[str, Any] = field(default_factory=lambda: {"allergens": [], "diet": None})
    pending: set[str] = field(default_factory=set)  # acknowledgements the assistant asked the user about
    granted: set[str] = field(default_factory=set)  # acknowledgements the user gave; valid until the cart changes
    touched: float = 0.0

    # ---- turn lifecycle
    def begin_turn(self, user_text: str) -> None:
        found = extract_constraints(user_text)
        for a in found["allergens"]:
            if a not in self.constraints["allergens"]:
                self.constraints["allergens"].append(a)
        if found["diet"]:
            self.constraints["diet"] = _stricter(self.constraints["diet"], found["diet"])
        if is_affirmative(user_text):
            if self.phase == "PREVIEWED" and self.held_confirmation:
                self.phase = "CONFIRMED"
            self.granted |= self.pending  # only what a tool refusal made the assistant ask about
        self.pending = set()

    def end_turn(self) -> None:
        if self.phase == "CONFIRMED":  # a yes only authorises the turn it was given in
            self.phase = "PREVIEWED"

    # ---- tool gate
    def before_call(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], dict | None]:
        """Returns (args to send, synthetic refusal or None). Code, not the prompt, decides."""
        args = dict(args or {})
        if name in ("search_restaurants", "get_menu", "add_to_cart"):
            args.pop("avoid_allergens", None)
            args.pop("diet", None)
            if self.constraints["allergens"]:
                args["avoid_allergens"] = list(self.constraints["allergens"])
            if self.constraints["diet"]:
                args["diet"] = self.constraints["diet"]
        if name == "add_to_cart":
            args["replace_cart"] = "replace_cart" in self.granted
            self.granted.discard("replace_cart")  # one use
        if name == "preview_order":
            args = {
                "acknowledge_over_budget": "over_budget" in self.granted,
                "acknowledge_high_value": "high_value" in self.granted,
            }
        if name == "place_order":
            if not self.held_confirmation:
                return {}, _refusal("NO_PREVIEW", "There is no order preview yet. Call preview_order and show it to the user first.")
            if self.phase != "CONFIRMED":
                return {}, _refusal(
                    "NOT_CONFIRMED",
                    "The user has not said yes to this preview in their latest message. Show the preview and ask them to confirm.",
                )
            args = {"confirmation_id": self.held_confirmation}
        return args, None

    def after_call(self, name: str, ok: bool, body: dict[str, Any]) -> dict[str, Any]:
        """Updates state from a tool result. Returns the body the model is allowed to see."""
        if not ok:
            code = (body.get("error") or {}).get("code")
            detail = (body.get("error") or {}).get("detail") or {}
            if code == "HIGH_VALUE_ACK_REQUIRED":
                self.pending.add("high_value")
            elif code == "BUDGET_EXCEEDED":
                self.pending.add("over_budget")
            elif code == "CART_RESTAURANT_CONFLICT":
                self.pending.add("replace_cart")
            if name == "place_order" and code in ("CONFIRMATION_EXPIRED", "CONFIRMATION_CART_CHANGED", "CONFIRMATION_USED", "CONFIRMATION_INVALID"):
                self.held_confirmation, self.phase = None, "CART_BUILDING"
            _ = detail
            return body
        if name == "add_to_cart":
            if self.phase in ("PREVIEWED", "CONFIRMED"):
                self.held_confirmation, self.last_preview = None, None
            self.phase = "CART_BUILDING"
            self.granted.clear()  # acknowledgements were for the old cart
        elif name == "preview_order":
            self.held_confirmation = body.get("confirmation_id")
            self.last_preview = body
            self.phase = "PREVIEWED"
            shown = dict(body)
            shown["confirmation_id"] = "(held by the system)"  # the model never sees or handles the id
            shown["next_step"] = "Show this preview to the user and ask them to reply yes to place the order."
            return shown
        elif name == "place_order":
            self.held_confirmation, self.last_preview, self.phase = None, None, "ORDERED"
            self.granted.clear()
        return body


def _stricter(a: str | None, b: str) -> str:
    rank = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
    return b if a is None or rank.get(b, 0) > rank.get(a, 0) else a


def _refusal(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}
