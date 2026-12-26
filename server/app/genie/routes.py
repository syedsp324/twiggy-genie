"""Genie HTTP routes: streaming chat, live order tracking, greeting."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import security, service
from ..kernel import Refusal
from .agent import meal_bucket, run_turn
from .guard import Conversation
from .llm import AllProvidersFailed, llm_from_env


def _root_cause(exc: BaseException) -> BaseException:
    """Unwrap ExceptionGroup (anyio/MCP task groups) to the first real error."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


_KIND_TEXT = {"quota": "free quota used up", "rate": "rate-limited", "gone": "model not available",
              "busy": "busy or timing out", "bad": "rejected the request"}


def _friendly_error(exc: BaseException) -> str:
    from .llm import LLMUnavailable
    if isinstance(exc, LLMUnavailable):
        parts = [f"{name.split('/')[-1]}: {_KIND_TEXT.get(kind, kind)}" for name, (kind, _w) in exc.failures.items()]
        waits = [w for (k, w) in exc.failures.values() if k in ("rate", "busy")]
        hint = f" Try again in about {int(min(waits)) + 1}s." if waits and min(waits) <= 60 else " Try again in a few minutes."
        return "Every AI model is unavailable right now (" + "; ".join(parts) + ")." + hint
    if isinstance(exc, AllProvidersFailed):
        return "The AI providers are busy or rate-limited right now. Your cart is unchanged. Please send your message again in a few seconds."
    if isinstance(exc, asyncio.TimeoutError):
        return "The AI provider took too long to respond. Please try again in a moment."
    status = getattr(exc, "status_code", None)
    if status == 404:
        return "The AI model was not found (HTTP 404). Check LLM_MODEL; run `python scripts/check_llm.py` on the server."
    if status in (401, 403):
        return "The AI provider rejected the API key. Check LLM_API_KEY."
    if status == 429:
        return "The AI provider is rate-limiting requests. Wait a moment and try again."
    return f"Genie hit a problem: {type(exc).__name__}. Please try again."

import logging
log = logging.getLogger('genie')
router = APIRouter(prefix="/api")

_conversations: dict[str, Conversation] = {}
_locks: dict[str, asyncio.Lock] = {}
_tasks: set[asyncio.Task] = set()
_TTL = 6 * 3600


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None


def _bearer(request: Request) -> str | None:
    parts = request.headers.get("authorization", "").split()
    return parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else None


def _profile(request: Request, token: str | None) -> dict | None:
    with request.app.state.database.session() as db:
        u = security.user_for_token(db, token)
        if u is None:
            return None
        return {"id": u.id, "name": u.name, "city": u.city, "address": u.address, "diet": u.diet,
                "allergens": list(u.allergens or []), "budget": u.budget}


def _unauthorized() -> HTTPException:
    return HTTPException(401, detail={"error": {"code": "UNAUTHORIZED", "message": "A valid bearer token is required."}})


def _get_conversation(cid: str | None, user_id: str) -> Conversation:
    now = time.time()
    for k in [k for k, c in _conversations.items() if now - c.touched > _TTL]:
        _conversations.pop(k, None)
        _locks.pop(k, None)
    conv = _conversations.get(cid or "")
    if conv is None or conv.user_id != user_id:  # another user's id is treated as unknown
        conv = Conversation(id=uuid.uuid4().hex, user_id=user_id)
        _conversations[conv.id] = conv
        _locks[conv.id] = asyncio.Lock()
    conv.touched = now
    return conv


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.post("/chat")
async def chat(request: Request, body: ChatIn):
    token = _bearer(request)
    profile = await anyio.to_thread.run_sync(_profile, request, token)
    if profile is None or token is None:
        raise _unauthorized()
    llm = request.app.state.llm or llm_from_env()
    if llm is None:
        return JSONResponse({"error": {"code": "LLM_NOT_CONFIGURED",
                                       "message": "Set LLM_API_KEY (Gemini) or GROQ_API_KEY on the server to enable Genie."}}, status_code=503)
    conv = _get_conversation(body.conversation_id, profile["id"])
    lock = _locks[conv.id]
    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    async def emit(ev: dict) -> None:
        await queue.put(ev)

    async def worker() -> None:
        try:
            async with lock:
                await asyncio.wait_for(
                    run_turn(conv, profile, body.message, llm=llm, mcp_url=request.app.state.mcp_url,
                             token=token, emit=emit),
                    timeout=float(os.getenv("TURN_TIMEOUT", "150")))
        except Exception as exc:  # noqa: BLE001
            root = _root_cause(exc)
            log.warning("chat turn failed: %s: %s", type(root).__name__, str(root)[:300])
            await queue.put({"type": "error", "message": _friendly_error(root)})
            print("genie error:", repr(exc))
        finally:
            await queue.put(None)

    task = asyncio.create_task(worker())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)

    async def gen():
        while True:
            ev = await queue.get()
            if ev is None:
                break
            yield _sse(ev)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/orders/{order_id}/stream")
async def order_stream(request: Request, order_id: str):
    """Live order tracking pushed to the client as server-sent events."""
    token = _bearer(request)
    database = request.app.state.database

    def snapshot() -> dict | None:
        with database.session() as db:
            user = security.user_for_token(db, token)
            if user is None:
                return None
            try:
                return service.track_order(db, user, order_id).model_dump()
            except Refusal as ref:
                return {"error": ref.to_dict()}

    first = await anyio.to_thread.run_sync(snapshot)
    if first is None:
        raise _unauthorized()
    if "error" in first:
        raise HTTPException(404, detail={"error": first["error"]})

    async def gen():
        last_key, deadline, snap = None, time.time() + 1800, first
        while True:
            key = (snap["status"], snap["minutes_remaining"])
            if key != last_key:
                last_key = key
                yield _sse({"type": "status", "order": snap})
            if snap["status"] in ("DELIVERED", "CANCELLED") or time.time() > deadline or await request.is_disconnected():
                break
            await asyncio.sleep(1)
            snap = await anyio.to_thread.run_sync(snapshot) or snap

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


_SUGGESTIONS: dict[str, list[str]] = {
    "breakfast": ["a light South Indian breakfast", "something quick under 200"],
    "lunch": ["a filling lunch under 300", "biryani for two"],
    "snacks": ["some chaat under 150", "a dessert under 150"],
    "dinner": ["dinner under 350, not too spicy", "something spicy that arrives in 30 minutes"],
    "late night": ["a quick late-night bite", "a dessert under 150"],
}


@router.get("/greeting")
async def greeting(request: Request):
    token = _bearer(request)

    def load() -> dict | None:
        with request.app.state.database.session() as db:
            user = security.user_for_token(db, token)
            if user is None:
                return None
            return {"usual": service.usual_orders(db, user), "name": user.name}

    data = await anyio.to_thread.run_sync(load)
    if data is None:
        raise _unauthorized()
    bucket = meal_bucket()
    return {"name": data["name"], "meal": bucket, "suggestions": _SUGGESTIONS[bucket], "usual": data["usual"]}


def attach(app: Any, *, llm: Any = None, mcp_url: str | None = None) -> None:
    app.state.llm = llm
    app.state.mcp_url = mcp_url
