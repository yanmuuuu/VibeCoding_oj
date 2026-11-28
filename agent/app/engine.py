from __future__ import annotations

import asyncio
import contextvars
import logging
from typing import Any, AsyncIterator, TypedDict

from langgraph.graph import END, START, StateGraph

from .constants import (
    CHITCHAT,
    GENERIC_ERROR,
    HIDDEN,
    NEED_INDEX,
    NO_ORDINAL,
    NOT_REFERENCE,
    ORDINAL_MISSING,
    PICK_ONE,
)
from .parsing import (
    absent_methods,
    asks_solution,
    extract_json_object,
    keyword_terms,
    parse_message,
    resolve_difficulty,
    resolve_skip,
)
from .prompts import (
    answer_messages,
    ensure_not_reference,
    grounded_reason,
    intent_messages,
    public_fields,
    sanitize_explanation,
)
from .streaming import FenceFilter, ProtocolParser
from .types import Prefs

log = logging.getLogger("miooj.agent")
emit_queue: contextvars.ContextVar[asyncio.Queue] = contextvars.ContextVar("agent_emit_queue")


class AgentState(TypedDict, total=False):
    user_id: int
    conversation_id: int
    message: str
    difficulty_set: bool
    difficulty_value: str
    skip_set: bool
    skip_value: bool
    intent: str
    halt: bool
    halt_reply: str
    difficulty: str
    skip_solved: bool
    ask_solution: bool
    named_ids: list[int]
    notes: list[str]
    focus_topics: list[str]
    filters: dict
    save_prefs: bool
    saved_prefs: dict
    candidate_ids: list[int]
    ranked_ids: list[int]
    reply: str
    explanation: str
    model_ids: list[int]
    reasons: dict


class Engine:
    """固定步骤的 LangGraph。模型不能自己添加工具。"""

    def __init__(self, repo, vectors, chat, embedder, reranker, settings) -> None:
        self.repo = repo
        self.vectors = vectors
        self.chat = chat
        self.embedder = embedder
        self.reranker = reranker
        self.settings = settings
        self.graph = self._compile()

    def _compile(self):
        graph = StateGraph(AgentState)
        graph.add_node("classify", self.classify)
        graph.add_node("parse", self.parse)
        graph.add_node("recall", self.recall)
        graph.add_node("visibility", self.visibility)
        graph.add_node("rerank", self.rerank)
        graph.add_node("generate", self.generate)
        graph.add_edge(START, "classify")
        graph.add_edge("classify", "parse")
        graph.add_conditional_edges(
            "parse",
            self.after_parse,
            {"recall": "recall", "generate": "generate"},
        )
        graph.add_edge("recall", "visibility")
        graph.add_edge("visibility", "rerank")
        graph.add_edge("rerank", "generate")
        graph.add_edge("generate", END)
        return graph.compile()

    async def events(
        self,
        *,
        user_id: int,
        conversation_id: int,
        message: str,
        difficulty_set: bool,
        difficulty_value: str,
        skip_set: bool,
        skip_value: bool,
    ) -> AsyncIterator[tuple[str, dict]]:
        queue: asyncio.Queue = asyncio.Queue()
        result: dict[str, Any] = {}

        async def runner() -> None:
            emit_queue.set(queue)
            try:
                result["state"] = await self.graph.ainvoke(
                    {
                        "user_id": user_id,
                        "conversation_id": conversation_id,
                        "message": message,
                        "difficulty_set": difficulty_set,
                        "difficulty_value": difficulty_value,
                        "skip_set": skip_set,
                        "skip_value": skip_value,
                        "named_ids": [],
                        "notes": [],
                        "candidate_ids": [],
                        "ranked_ids": [],
                        "model_ids": [],
                        "reasons": {},
                        "filters": {"difficulty": "", "skip_solved": False},
                    }
                )
            except Exception as exc:
                result["error"] = exc
                log.warning("turn failed conv=%s error=%s", conversation_id, type(exc).__name__)
            finally:
                await queue.put(None)

        task = asyncio.create_task(runner())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                kind, payload = item
                if kind == "meta":
                    yield (
                        "meta",
                        {"conversation_id": conversation_id, "intent": payload["intent"]},
                    )
                else:
                    yield (kind, payload)
            if result.get("error") or "state" not in result:
                yield ("error", {"message": GENERIC_ERROR})
                return
            try:
                event = await self._commit_done(result["state"])
            except Exception as exc:
                log.warning("turn save failed conv=%s error=%s", conversation_id, type(exc).__name__)
                yield ("error", {"message": GENERIC_ERROR})
                return
            yield event
        finally:
            if not task.done():
                task.cancel()
                with contextlib_suppress():
                    await task

    async def classify(self, state: AgentState, config=None) -> dict:
        text = await self.chat.complete(intent_messages(state["message"]))
        data = extract_json_object(text)
        intent = data.get("intent")
        if intent not in {"recommend", "explain", "chitchat"}:
            raise ValueError("intent")
        await emit_queue.get().put(("meta", {"intent": intent}))
        return {"intent": intent}

    def after_parse(self, state: AgentState) -> str:
        if state.get("halt") or state.get("intent") == "chitchat":
            return "generate"
        return "recall"

    async def parse(self, state: AgentState, config=None) -> dict:
        message = state["message"]
        intent = state["intent"]
        parsed = parse_message(message)
        prefs = await self.repo.get_prefs(state["user_id"])
        difficulty = resolve_difficulty(
            parsed, state.get("difficulty_set", False), state.get("difficulty_value", ""), prefs.default_difficulty
        )
        skip = resolve_skip(parsed, state.get("skip_set", False), state.get("skip_value", False), prefs.skip_solved)
        topics = parsed.persist_topics if parsed.persist_topics is not None else list(prefs.focus_topics)
        saved = {
            "default_difficulty": parsed.persist_difficulty or prefs.default_difficulty,
            "skip_solved": prefs.skip_solved if parsed.persist_skip is None else parsed.persist_skip,
            "focus_topics": list(topics if parsed.persist_topics is not None else prefs.focus_topics),
        }
        if parsed.persist_topics is not None:
            saved["focus_topics"] = list(parsed.persist_topics)
        update = {}
        if parsed.persist_skip is not None:
            update["skip_solved"] = parsed.persist_skip
        if parsed.persist_difficulty:
            update["default_difficulty"] = parsed.persist_difficulty
        if parsed.persist_topics is not None:
            update["focus_topics"] = list(parsed.persist_topics)
        applied_difficulty = difficulty if intent == "recommend" else ""
        applied_skip = skip if intent == "recommend" else False
        resolved = await self._resolve_mentions(
            parsed,
            await self.repo.last_recommend_ids(state["conversation_id"]),
            await self.repo.last_locked_id(state["conversation_id"]),
            intent,
        )
        return {
            "halt": resolved["halt"],
            "halt_reply": resolved["halt_reply"],
            "named_ids": resolved["named_ids"],
            "notes": resolved["notes"],
            "difficulty": applied_difficulty,
            "skip_solved": applied_skip,
            "ask_solution": intent == "explain" and asks_solution(message),
            "focus_topics": topics,
            "filters": {"difficulty": applied_difficulty, "skip_solved": applied_skip},
            "save_prefs": bool(update),
            "saved_prefs": saved,
        }

    async def _resolve_mentions(self, parsed, previous_ids: list[int], locked_id: int | None, intent: str) -> dict:
        notes: list[str] = []
        if parsed.ordinals and not previous_ids:
            return self._halt(NO_ORDINAL)
        named: list[int] = []
        hidden = False
        ambiguous: list[list] = []
        for ordinal in parsed.ordinals:
            index = ordinal - 1
            if index < 0 or index >= len(previous_ids):
                return self._halt(ORDINAL_MISSING)
            named.append(previous_ids[index])
        for display_index in parsed.display_indexes:
            rows = await self.repo.visible_by_display_index(display_index)
            if not rows:
                hidden = True
            elif len(rows) > 1:
                ambiguous.append(rows)
            else:
                named.append(rows[0].id)
        if parsed.bare_number is not None:
            rows = await self.repo.visible_by_display_index(parsed.bare_number)
            if not rows:
                hidden = True
            elif len(rows) > 1:
                ambiguous.append(rows)
            else:
                named.append(rows[0].id)
        for question_id in parsed.question_ids:
            question = await self.repo.get_question(question_id)
            if question is None or question.is_visible != 1:
                hidden = True
            else:
                named.append(question.id)
        named = _unique(named)
        if intent == "explain":
            if ambiguous:
                return self._halt(_choice_text(ambiguous))
            if len(named) > 1:
                questions = []
                for question_id in named:
                    question = await self.repo.get_question(question_id)
                    if question is not None:
                        questions.append(question)
                text = _question_choice(questions)
                if hidden:
                    text = HIDDEN + text
                return self._halt(text)
            if hidden and not named:
                return self._halt(HIDDEN)
            if hidden and named:
                question = await self.repo.get_question(named[0])
                title = f"展示题号 {question.display_index} {question.title}。" if question else ""
                return self._halt(HIDDEN + title + PICK_ONE)
            if not named:
                if locked_id is None:
                    return self._halt(NEED_INDEX)
                named = [locked_id]
            return {"halt": False, "halt_reply": "", "named_ids": named, "notes": []}
        if hidden:
            notes.append(HIDDEN)
        for group in ambiguous:
            notes.append(_choice_text([group]))
        return {"halt": False, "halt_reply": "", "named_ids": named, "notes": notes}

    async def recall(self, state: AgentState, config=None) -> dict:
        if state.get("intent") == "explain":
            question_id = state["named_ids"][0]
            question = await self.repo.get_question(question_id)
            if question is None or question.is_visible != 1:
                return {"halt": True, "halt_reply": HIDDEN, "candidate_ids": [], "ranked_ids": []}
            return {"candidate_ids": [question_id]}
        difficulty = state.get("difficulty") or None
        exclude = set()
        if state.get("skip_solved"):
            exclude = await self.repo.ac_ids(state["user_id"])
        terms = keyword_terms(state["message"], state.get("focus_topics") or [])
        keyword_ids = await self.repo.keyword_search(
            terms, state["message"], difficulty, exclude, self.settings.recall_limit
        )
        embedding = await self.embedder.embed(state["message"])
        vector_ids = await self.vectors.search(embedding, self.settings.recall_limit, difficulty, exclude)
        keyword_ids = await self._searchable(keyword_ids)
        vector_ids = await self._searchable(vector_ids)
        notes = list(state.get("notes") or [])
        named_ids = []
        for question_id in state.get("named_ids") or []:
            question = await self.repo.get_question(question_id)
            if question is None or question.is_visible != 1:
                if HIDDEN not in notes:
                    notes.append(HIDDEN)
                continue
            if difficulty and question.difficulty != difficulty:
                notes.append(
                    f"展示题号 {question.display_index}《{question.title}》的难度是{question.difficulty}，没有放进列表。"
                )
                continue
            if question_id in exclude:
                notes.append(f"展示题号 {question.display_index}《{question.title}》你已经通过，没有放进列表。")
                continue
            named_ids.append(question_id)
        union = _unique(keyword_ids + vector_ids + named_ids)
        return {"candidate_ids": union, "notes": notes}

    async def visibility(self, state: AgentState, config=None) -> dict:
        if state.get("halt"):
            return {"candidate_ids": []}
        rows = await self.repo.questions_by_ids(list(state.get("candidate_ids") or []))
        kept = [
            question_id
            for question_id in state.get("candidate_ids") or []
            if question_id in rows and rows[question_id].is_visible == 1
        ]
        if state.get("intent") == "explain" and not kept:
            return {"halt": True, "halt_reply": HIDDEN, "candidate_ids": [], "ranked_ids": []}
        return {"candidate_ids": kept}

    async def rerank(self, state: AgentState, config=None) -> dict:
        if state.get("halt"):
            return {"ranked_ids": []}
        ids = list(state.get("candidate_ids") or [])
        if state.get("intent") == "explain":
            return {"ranked_ids": ids[:1]}
        if not ids:
            return {"ranked_ids": []}
        rows = await self.repo.questions_by_ids(ids)
        documents = []
        kept_ids = []
        for question_id in ids:
            question = rows.get(question_id)
            if question is None:
                continue
            method = await self.repo.get_method(question_id)
            summary = method.method_summary if method else ""
            documents.append(f"标题：{question.title}\n难度：{question.difficulty}\n方法摘要：{summary}")
            kept_ids.append(question_id)
        scores = await self.reranker.rerank(state["message"], documents)
        order = sorted(range(len(kept_ids)), key=lambda index: scores[index], reverse=True)
        ranked = [kept_ids[index] for index in order[: self.settings.rerank_top_n]]
        return {"ranked_ids": ranked}

    async def generate(self, state: AgentState, config=None) -> dict:
        queue = emit_queue.get()
        if state.get("halt"):
            reply = await _stream_fixed(queue, state.get("halt_reply") or "")
            return {"reply": reply, "explanation": "", "model_ids": [], "reasons": {}}
        if state.get("intent") == "chitchat":
            reply = await _stream_fixed(queue, CHITCHAT)
            return {"reply": reply, "explanation": "", "model_ids": [], "reasons": {}}
        ranked = list(state.get("ranked_ids") or [])
        ask = bool(state.get("ask_solution"))
        rows = await self.repo.questions_by_ids(ranked)
        absent: list[str] = []
        questions_payload: list[dict] = []
        if state.get("intent") == "explain" and ranked:
            question = rows[ranked[0]]
            if ask:
                method = await self.repo.get_method(question.id)
                solution = await self.repo.get_solution(question.id)
                summary = method.method_summary if method else ""
                absent = absent_methods(state["message"], summary)
                questions_payload.append(
                    {
                        "question_id": question.id,
                        "display_index": question.display_index,
                        "title": question.title,
                        "difficulty": question.difficulty,
                        "method_summary": summary,
                        "solution_summary": solution,
                    }
                )
            else:
                payload = {"question_id": question.id, "display_index": question.display_index}
                payload.update(public_fields(question))
                questions_payload.append(payload)
        else:
            for question_id in ranked:
                question = rows.get(question_id)
                if question is None:
                    continue
                method = await self.repo.get_method(question_id)
                questions_payload.append(
                    {
                        "question_id": question.id,
                        "display_index": question.display_index,
                        "title": question.title,
                        "difficulty": question.difficulty,
                        "method_summary": method.method_summary if method else "",
                    }
                )
        history = await self.repo.recent_rounds(state["conversation_id"], self.settings.history_rounds)
        messages = answer_messages(
            history,
            state["message"],
            state["intent"],
            questions_payload,
            list(state.get("notes") or []),
            ask,
            absent,
        )
        parser = ProtocolParser()
        fences = {"reply": FenceFilter(), "explanation": FenceFilter()}
        reply_parts: list[str] = []
        expl_parts: list[str] = []
        expl_buf: list[str] = []
        if state.get("intent") == "recommend" and state.get("notes"):
            prefix = "\n".join(state["notes"]) + "\n"
            reply_parts.append(prefix)
            await queue.put(("delta", {"field": "reply", "text": prefix}))

        async def emit(field: str, piece: str) -> None:
            if not piece or (field == "explanation" and not ask):
                return
            if field == "explanation" and absent:
                expl_buf.append(piece)
                return
            bucket = reply_parts if field == "reply" else expl_parts
            bucket.append(piece)
            await queue.put(("delta", {"field": field, "text": piece}))

        async def consume(pieces: list[tuple[str, str]]) -> None:
            for field, text in pieces:
                if field == "explanation" and not ask:
                    continue
                target = fences["explanation" if field == "explanation" else "reply"]
                for piece in target.feed(text):
                    await emit(field, piece)

        async for chunk in self.chat.stream(messages):
            await consume(parser.feed(chunk))
        await consume(parser.finish())
        for field in ("reply", "explanation"):
            for piece in fences[field].finish():
                await emit(field, piece)
        reply = "".join(reply_parts)
        if ask and absent:
            explanation = sanitize_explanation("".join(expl_buf), absent)
            if explanation:
                await queue.put(("delta", {"field": "explanation", "text": explanation}))
        else:
            explanation = "".join(expl_parts)
        if ask and "标程" not in reply + explanation:
            explanation = ensure_not_reference(explanation)
            await queue.put(("delta", {"field": "explanation", "text": NOT_REFERENCE}))
        return {
            "reply": reply,
            "explanation": explanation if ask else "",
            "model_ids": parser.question_ids,
            "reasons": parser.reasons,
        }

    async def _searchable(self, ids: list[int]) -> list[int]:
        kept = []
        for question_id in ids:
            method = await self.repo.get_method(question_id)
            if method and method.milvus_synced and method.method_summary.strip():
                kept.append(question_id)
        return kept

    async def _commit_done(self, state: AgentState) -> tuple[str, dict]:
        intent = state.get("intent") or "chitchat"
        reply = state.get("reply") or ""
        explanation = state.get("explanation") or ""
        allowed = [question_id for question_id in state.get("ranked_ids") or []]
        allowed_set = set(allowed)
        accepted = []
        for raw in state.get("model_ids") or []:
            if isinstance(raw, bool) or not isinstance(raw, int):
                continue
            if raw in allowed_set and raw not in accepted:
                accepted.append(raw)
        rows = await self.repo.questions_by_ids(accepted)
        problems = []
        reasons = state.get("reasons") or {}
        for question_id in accepted:
            question = rows.get(question_id)
            if question is None or question.is_visible != 1:
                continue
            method = await self.repo.get_method(question_id)
            summary = method.method_summary if method else ""
            reason = reasons.get(question_id) or reasons.get(str(question_id)) or ""
            problems.append(
                {
                    "id": question.id,
                    "display_index": question.display_index,
                    "title": question.title,
                    "difficulty": question.difficulty,
                    "reason": grounded_reason(str(reason), summary),
                    "href": f"#/problems/{question.id}",
                }
            )
        include_explanation = bool(state.get("ask_solution")) and not state.get("halt") and bool(problems)
        if not include_explanation:
            explanation = ""
        payload = {
            "conversation_id": state["conversation_id"],
            "intent": intent,
            "reply": reply,
            "problems": problems,
        }
        if include_explanation:
            payload["explanation"] = explanation
        public = reply if not explanation else reply + "\n" + explanation
        if intent == "explain" and problems:
            shown = problems[0]
            model_text = f"讲解了展示题号 {shown['display_index']}（question_id={shown['id']}）"
            locked = shown["id"]
        else:
            model_text = reply
            locked = None
        prefs = None
        if state.get("save_prefs"):
            saved = state.get("saved_prefs") or {}
            prefs = Prefs(
                user_id=state["user_id"],
                default_difficulty=saved.get("default_difficulty") or "",
                skip_solved=bool(saved.get("skip_solved", False)),
                focus_topics=list(saved.get("focus_topics") or []),
            )
        await self.repo.commit_turn(
            conversation_id=state["conversation_id"],
            user_id=state["user_id"],
            user_text=state["message"],
            content_public=public,
            content_for_model=model_text,
            question_ids=[item["id"] for item in problems],
            display_indexes=[item["display_index"] for item in problems],
            difficulty=state.get("filters", {}).get("difficulty", ""),
            skip_solved=bool(state.get("filters", {}).get("skip_solved", False)),
            locked_question_id=locked,
            intent=intent,
            candidate_ids=list(state.get("ranked_ids") or []),
            filters=dict(state.get("filters") or {}),
            prefs=prefs,
        )
        log.info("turn done conv=%s intent=%s", state["conversation_id"], intent)
        return ("done", payload)

    @staticmethod
    def _halt(text: str) -> dict:
        return {"halt": True, "halt_reply": text, "named_ids": [], "notes": []}


def _unique(values: list[int]) -> list[int]:
    seen = set()
    out = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _choice_text(groups: list[list]) -> str:
    chunks = []
    for group in groups:
        shown = "；".join(f"展示题号 {row.display_index} {row.title}" for row in group)
        chunks.append(shown)
    return "。".join(chunks) + "。" + PICK_ONE


def _question_choice(questions: list) -> str:
    shown = "；".join(f"展示题号 {question.display_index} {question.title}" for question in questions)
    return shown + "。" + PICK_ONE


async def _stream_fixed(queue: asyncio.Queue, text: str) -> str:
    parts = []
    size = 24
    for index in range(0, len(text), size):
        piece = text[index : index + size]
        parts.append(piece)
        await queue.put(("delta", {"field": "reply", "text": piece}))
    return "".join(parts)


class contextlib_suppress:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return exc_type is not None and issubclass(exc_type, asyncio.CancelledError)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return exc_type is not None and issubclass(exc_type, asyncio.CancelledError)
