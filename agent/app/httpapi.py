from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .constants import BUSY, CONV_BUSY, GENERIC_ERROR
from .limiter import Limiter, RateLimiter

log = logging.getLogger("miooj.agent")


def keys_match(provided: str, expected: str) -> bool:
    if not expected:
        return False
    left = hashlib.sha256(provided.encode("utf-8")).digest()
    right = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(left, right)


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _prefs_body(prefs) -> dict:
    return {
        "default_difficulty": prefs.default_difficulty or "",
        "skip_solved": bool(prefs.skip_solved),
        "focus_topics": list(prefs.focus_topics or []),
    }


def create_app(settings, repo, vectors, engine, indexer, limiter: Limiter, rate: RateLimiter) -> FastAPI:
    app = FastAPI()
    app.state.tasks = set()

    def spawn(coro) -> None:
        task = asyncio.create_task(coro)
        app.state.tasks.add(task)
        task.add_done_callback(app.state.tasks.discard)

    async def current_user(request: Request):
        user = await repo.session(request.cookies.get("token", ""))
        if user is None or user.is_banned:
            return None
        return user

    @app.get("/api/agent/health")
    async def health():
        mysql_ok = postgres_ok = milvus_ok = False
        try:
            mysql_ok = bool(await repo.ping_mysql())
        except Exception:
            mysql_ok = False
        try:
            postgres_ok = bool(await repo.ping_pg())
        except Exception:
            postgres_ok = False
        try:
            milvus_ok = bool(await vectors.ping())
        except Exception:
            milvus_ok = False
        return {
            "ok": bool(mysql_ok and postgres_ok and milvus_ok),
            "mysql": mysql_ok,
            "postgres": postgres_ok,
            "milvus": milvus_ok,
        }

    @app.get("/api/agent/prefs")
    async def get_prefs(request: Request):
        user = await current_user(request)
        if user is None:
            return JSONResponse(status_code=401, content={"message": "未登录"})
        return _prefs_body(await repo.get_prefs(user.user_id))

    @app.delete("/api/agent/prefs")
    async def delete_prefs(request: Request):
        user = await current_user(request)
        if user is None:
            return JSONResponse(status_code=401, content={"message": "未登录"})
        return _prefs_body(await repo.delete_prefs(user.user_id))

    @app.post("/api/agent/chat")
    async def chat(request: Request):
        user = await current_user(request)
        if user is None:
            return JSONResponse(status_code=401, content={"message": "未登录"})
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"message": "请求不正确"})
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"message": "请求不正确"})
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            return JSONResponse(status_code=400, content={"message": "请输入内容"})
        if len(message) > settings.max_message_chars:
            return JSONResponse(status_code=400, content={"message": "消息过长"})
        difficulty_set = "difficulty" in body
        difficulty_value = ""
        if difficulty_set:
            difficulty_value = body.get("difficulty")
            if not isinstance(difficulty_value, str) or difficulty_value not in {"", "简单", "中等", "困难"}:
                return JSONResponse(status_code=400, content={"message": "请求不正确"})
        skip_set = "skip_solved" in body and isinstance(body.get("skip_solved"), bool)
        skip_value = bool(body.get("skip_solved")) if skip_set else False
        conv_id = None
        if body.get("conversation_id") is not None:
            raw_id = body.get("conversation_id")
            if isinstance(raw_id, bool) or not isinstance(raw_id, int):
                return JSONResponse(status_code=400, content={"message": "请求不正确"})
            conv_id = raw_id
            if not await repo.owns_conversation(conv_id, user.user_id):
                return JSONResponse(status_code=404, content={"message": "对话不存在"})
        if not rate.allow(user.user_id):
            return JSONResponse(status_code=429, content={"message": "提问太频繁，请稍后再试"})
        acquired = await limiter.acquire(conv_id)
        if not acquired.ok:
            message_text = CONV_BUSY if acquired.reason == "conv" else BUSY
            return JSONResponse(status_code=429, content={"message": message_text})
        permit = acquired.permit
        try:
            if conv_id is None:
                conv_id = await repo.create_conversation(user.user_id)
                await permit.bind(conv_id)
        except Exception:
            await permit.release()
            log.warning("chat setup failed error=%s", "setup")
            return JSONResponse(status_code=500, content={"message": GENERIC_ERROR})

        async def gen():
            try:
                async for event, data in engine.events(
                    user_id=user.user_id,
                    conversation_id=conv_id,
                    message=message,
                    difficulty_set=difficulty_set,
                    difficulty_value=difficulty_value,
                    skip_set=skip_set,
                    skip_value=skip_value,
                ):
                    yield sse(event, data)
            finally:
                await permit.release()

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    def authorized(request: Request) -> bool:
        return keys_match(request.headers.get("x-agent-key", ""), settings.agent_internal_key)

    @app.post("/internal/reindex")
    async def reindex(request: Request):
        if not authorized(request):
            return JSONResponse(status_code=401, content={"message": "未授权"})
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"message": "请求不正确"})
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"message": "请求不正确"})

        async def run():
            try:
                if body.get("all") is True:
                    await indexer.reindex(all_questions=True)
                else:
                    await indexer.reindex(question_ids=_id_list(body))
            except Exception:
                log.warning("reindex failed")

        if body.get("all") is not True:
            try:
                _id_list(body)
            except ValueError:
                return JSONResponse(status_code=400, content={"message": "请求不正确"})
        spawn(run())
        return {"ok": True}

    @app.post("/internal/delete")
    async def delete(request: Request):
        if not authorized(request):
            return JSONResponse(status_code=401, content={"message": "未授权"})
        try:
            body = await request.json()
            ids = _id_list(body)
        except Exception:
            return JSONResponse(status_code=400, content={"message": "请求不正确"})

        async def run():
            try:
                for question_id in ids:
                    await indexer.delete_question(question_id)
            except Exception:
                log.warning("delete failed")

        spawn(run())
        return {"ok": True}

    return app


def _id_list(body: dict) -> list[int]:
    raw = body.get("question_ids")
    if not isinstance(raw, list) or not raw:
        raise ValueError("ids")
    ids = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("id")
        ids.append(item)
    return ids
