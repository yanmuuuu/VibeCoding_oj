from __future__ import annotations

import asyncio
import contextvars
import logging
import re
from typing import Any, AsyncIterator, TypedDict

from langgraph.graph import END, START, StateGraph

from .constants import (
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
from .preferences import INTENTS, describe, practice_changes, profile_changes
from .prompts import (
    clear_check_messages,
    personalize,
    answer_messages,
    ensure_not_reference,
    grounded_reason,
    intent_messages,
    public_fields,
    sanitize_explanation,
)
from .streaming import FenceFilter, ProtocolParser
from .types import Round, MethodView

log = logging.getLogger("miooj.agent")
emit_queue: contextvars.ContextVar[asyncio.Queue] = contextvars.ContextVar("agent_emit_queue")


class AgentState(TypedDict, total=False):
    user_id: int
    conversation_id: int
    message: str
    history: list[Round]
    personal: dict
    personal_changes: dict
    practice_changes: dict
    clear_personal: bool
    query: str
    excluded: list[int]
    methods: dict[int, MethodView]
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
    candidate_ids: list[int]
    ranked_ids: list[int]
    reply: str
    explanation: str
    model_ids: list[int]
    reasons: dict


MORE = re.compile(r"^(?:请|帮我)?(?:再来|换一批|换几道|再推荐|多来|还有吗|类似的|同类型)")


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
        graph.add_node("algorithm", self.algorithm)
        graph.add_edge("algorithm", END)
        graph.add_node("parse", self.parse)
        graph.add_node("recall", self.recall)
        graph.add_node("visibility", self.visibility)
        graph.add_node("rerank", self.rerank)
        graph.add_node("generate", self.generate)
        graph.add_edge(START, "classify")
        graph.add_conditional_edges(
            "classify", lambda state: "algorithm" if state["intent"] == "algorithm" else "parse",
            {"algorithm": "algorithm", "parse": "parse"},
        )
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
        history, personal = await asyncio.gather(
            self.repo.recent_rounds(state["conversation_id"], self.settings.history_rounds),
            self.repo.get_personal_prefs(state["user_id"]),
        )
        message = state["message"].strip()
        text = await self.chat.complete(intent_messages(message, history))
        try:
            decision = extract_json_object(text)
        except ValueError:
            decision = {}
        intent = decision.get("intent")
        if not isinstance(intent, str) or intent not in INTENTS:
            decision = {}
            refs = parse_message(message)
            if refs.ordinals or refs.display_indexes or refs.question_ids or refs.bare_number is not None:
                intent = "explain"
            elif "推荐" in message:
                intent = "recommend"
            else:
                intent = "chitchat"

        # Resolve short continuations deterministically when the model loses the reference.
        if intent in {"chitchat", "recommend", "explain", "algorithm"}:
            if MORE.match(message) and any(turn.intent == "recommend" for turn in history):
                intent = "recommend"
            elif message.rstrip("？?。") in {"继续", "接着讲", "继续讲", "为什么", "然后呢"} and history:
                intent = history[-1].intent if history[-1].intent in {"algorithm", "chitchat"} else "explain"

        query = message
        rewrite = decision.get("query")
        if intent == "search_titles":
            query = rewrite.strip() if isinstance(rewrite, str) else ""
        elif intent == "recommend" and isinstance(rewrite, str) and 0 < len(rewrite.strip()) <= 200:
            query = rewrite.strip()

        clear = False
        if intent == "memory_clear":
            # Deliberately omit history and the first prediction from the deletion check.
            check = await self.chat.complete(clear_check_messages(message))
            try:
                clear = extract_json_object(check).get("clear") is True
            except ValueError:
                pass
        changes = {}
        practice = {}
        if intent not in {"memory_clear", "memory_read", "preferences"}:
            changes = profile_changes(decision.get("profile"), message)
            practice = practice_changes(decision.get("practice"), message)
        await emit_queue.get().put(("meta", {"intent": intent}))
        return {
            "intent": intent, "history": history, "query": query,
            "personal": {**personal, **changes}, "personal_changes": changes,
            "practice_changes": practice, "clear_personal": clear,
        }

    async def algorithm(self, state: AgentState) -> dict:
        messages = [{"role": "system", "content": (
            "默认用中文讲清算法原理、适用条件和复杂度，必要时用小例子。"
            "不提供可提交代码，不声称访问题库、标程或用户数据。"
        )}]
        for turn in state["history"]:
            if turn.intent == "algorithm":
                messages.extend([{"role": "user", "content": turn.user_text},
                                 {"role": "assistant", "content": turn.content_for_model}])
        messages.append({"role": "user", "content": state["message"]})
        return await self.stream_reply(personalize(messages, state["personal"]))

    async def stream_reply(self, messages) -> dict:
        guard = FenceFilter()
        parts = []
        async for chunk in self.chat.stream(messages):
            for piece in guard.feed(chunk):
                parts.append(piece)
                await emit_queue.get().put(("delta", {"field": "reply", "text": piece}))
        for piece in guard.finish():
            parts.append(piece)
            await emit_queue.get().put(("delta", {"field": "reply", "text": piece}))
        return {"reply": "".join(parts)}

    def after_parse(self, state: AgentState) -> str:
        if state.get("halt") or state.get("intent") == "chitchat":
            return "generate"
        return "recall"

    async def parse(self, state: AgentState, config=None) -> dict:
        message = state["message"]
        intent = state["intent"]
        if intent == "progress":
            tried, solved = await self.repo.progress(state["user_id"])
            return self._halt(f"当前公开题中，你提交过 {tried} 道，通过 {solved} 道，还有 {tried - solved} 道未通过。")
        if intent == "memory_clear":
            if state["clear_personal"]:
                return self._halt("已清空个人长期记忆，刷题设置和历史消息仍保留。")
            return self._halt("没有删除任何记忆。若要全部清空，请明确说明要忘掉全部个人长期记忆。")
        if intent == "memory_read":
            return self._halt(describe(state["personal"]) or "目前还没有记录你的个人偏好。")
        if intent == "preferences":
            prefs = await self.repo.get_prefs(state["user_id"])
            topics = "、".join(prefs.focus_topics) or "不限"
            skip = "跳过" if prefs.skip_solved else "保留"
            profile = describe(state["personal"])
            return self._halt((profile + "。\n" if profile else "") +
                              f"你的默认难度为{prefs.default_difficulty or '不限'}，关注方向为{topics}，推荐时{skip}已通过的题。")
        if intent == "search_titles":
            term = state["query"]
            if not 1 <= len(term) <= 64 or not term.isprintable():
                return self._halt("想查哪个题名？请提供 1 到 64 字的关键词。")
            rows = await self.repo.search_titles(term)
            return self._halt("\n".join(f"第{number}题 {title}" for number, title in rows) or "未找到匹配的公开题。")
        if intent == "chitchat":
            return {}
        query = state["query"]
        excluded = set()
        previous = None
        if intent == "recommend" and MORE.match(message.strip()):
            for turn in reversed(state["history"]):
                if turn.intent != "recommend":
                    continue
                previous = previous or turn
                excluded.update(turn.question_ids)
                if not MORE.match(turn.user_text.strip()):
                    query = turn.user_text + " " + message
                    break
        parsed = parse_message(message)
        prefs = await self.repo.get_prefs(state["user_id"])
        changes = state["practice_changes"]
        difficulty = resolve_difficulty(
            parsed, state.get("difficulty_set", False), state.get("difficulty_value", ""),
            changes.get("default_difficulty", previous.difficulty if previous else prefs.default_difficulty),
        )
        skip = resolve_skip(
            parsed, state.get("skip_set", False), state.get("skip_value", False),
            changes.get("skip_solved", previous.skip_solved if previous else prefs.skip_solved),
        )
        topics = changes.get("focus_topics", prefs.focus_topics)
        applied_difficulty = difficulty if intent == "recommend" else ""
        applied_skip = skip if intent == "recommend" else False
        resolved = await self._resolve_mentions(
            parsed,
            await self.repo.last_recommend_ids(state["conversation_id"]),
            await self.repo.last_locked_id(state["conversation_id"]),
            intent,
        )
        return {
            "query": query,
            "excluded": sorted(excluded),
            "halt": resolved["halt"],
            "halt_reply": resolved["halt_reply"],
            "named_ids": resolved["named_ids"],
            "notes": resolved["notes"],
            "difficulty": applied_difficulty,
            "skip_solved": applied_skip,
            "ask_solution": intent == "explain" and asks_solution(message),
            "focus_topics": topics,
            "filters": {"difficulty": applied_difficulty, "skip_solved": applied_skip},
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
        exclude = set(state["excluded"])
        if state.get("skip_solved"):
            exclude |= await self.repo.ac_ids(state["user_id"])
        terms = keyword_terms(state["query"], state.get("focus_topics") or [])
        # A difficulty-only request is a catalog query, even without embeddings.
        terms = [term.removesuffix("题") if len(term) > 2 else term for term in terms]
        terms = [term for term in terms if term not in {"入门", "基础", "换一批", "再来", "还有吗", "再来点"}]
        keyword_ids = await self.repo.keyword_search(
            terms, state["query"], difficulty, exclude, self.settings.recall_limit
        )
        try:
            embedding = await self.embedder.embed(state["query"])
            vector_ids = await self.vectors.search(embedding, self.settings.recall_limit, difficulty, exclude)
        except Exception as exc:
            log.warning("vector recall unavailable: %s", type(exc).__name__)
            vector_ids = []
        candidates = _unique(keyword_ids + vector_ids)
        methods = await self.repo.methods(candidates)
        searchable = [
            qid for qid in candidates if qid not in exclude and qid in methods
            and (qid in keyword_ids or methods[qid].milvus_synced) and methods[qid].method_summary.strip()
            and (not difficulty or methods[qid].difficulty == difficulty)
        ]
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
        missing = [qid for qid in named_ids if qid not in methods]
        if missing:
            methods.update(await self.repo.methods(missing))
        union = _unique(searchable + named_ids)
        return {"candidate_ids": union, "notes": notes, "methods": methods}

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
            method = state["methods"].get(question_id)
            summary = method.method_summary if method else ""
            documents.append(f"标题：{question.title}\n难度：{question.difficulty}\n方法摘要：{summary}")
            kept_ids.append(question_id)
        if not documents:
            return {"ranked_ids": []}
        try:
            scores = await self.reranker.rerank(state["query"], documents)
            order = sorted(range(len(kept_ids)), key=lambda index: scores[index], reverse=True)
        except Exception as exc:
            log.warning("reranker unavailable: %s", type(exc).__name__)
            order = list(range(len(kept_ids)))
        ranked = [kept_ids[index] for index in order[: self.settings.rerank_top_n]]
        return {"ranked_ids": ranked}

    async def generate(self, state: AgentState, config=None) -> dict:
        queue = emit_queue.get()
        if state.get("halt"):
            reply = await _stream_fixed(queue, state.get("halt_reply") or "")
            return {"reply": reply, "explanation": "", "model_ids": [], "reasons": {}}
        if state.get("intent") == "chitchat":
            messages = [{"role": "system", "content": (
                "你是 MioOJ 的聊天伙伴。自然回应，不提供可提交代码。不要编造站内数据。"
                "本站通过自然对话自动更新偏好，无需用户手动保存。不要虚构设置页面、按钮或要求输入命令。"
                "可直接用自然语言查题名、询问刷题进度和管理偏好。不声称已执行未经确认的操作。"
                "推荐时系统可以自动查询并排除本人已通过题，无需提供列表。单纯更新偏好时请简短确认，不追加追问。"
            )}]
            if state["personal_changes"] or state["practice_changes"]:
                messages[0]["content"] += "本轮偏好更新已经确认，将自动跨会话保存。请自然回应，不提后台实现。"
            else:
                messages[0]["content"] += "本轮没有偏好变更，不要表示已新增、修改或清空记忆。"
            for turn in state["history"]:
                messages.extend([{"role": "user", "content": turn.user_text},
                                 {"role": "assistant", "content": turn.content_for_model}])
            messages.append({"role": "user", "content": state["message"]})
            return await self.stream_reply(personalize(messages, state["personal"]))
        ranked = list(state.get("ranked_ids") or [])
        if not ranked and state["intent"] == "recommend" and not state.get("notes"):
            text = "没有找到其他符合条件的公开题，可以放宽难度或换个关键词。"
            return {"reply": await _stream_fixed(queue, text), "model_ids": []}
        ask = bool(state.get("ask_solution"))
        rows = await self.repo.questions_by_ids(ranked)
        absent: list[str] = []
        questions_payload: list[dict] = []
        if state.get("intent") == "explain" and ranked:
            question = rows.get(ranked[0])
            if question is None or question.is_visible != 1:
                return {"reply": await _stream_fixed(queue, HIDDEN), "model_ids": []}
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
                if question is None or question.is_visible != 1:
                    continue
                method = state["methods"].get(question_id)
                questions_payload.append(
                    {
                        "question_id": question.id,
                        "display_index": question.display_index,
                        "title": question.title,
                        "difficulty": question.difficulty,
                        "method_summary": method.method_summary if method else "",
                    }
                )
        messages = answer_messages(
            state["history"],
            state["message"],
            state["intent"],
            questions_payload,
            list(state.get("notes") or []),
            ask,
            absent,
        )
        personalize(messages, state["personal"])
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
        # Only the server resolves the single explanation target. Some models
        # omit @@IDS or echo the display number, which must not break follow-ups.
        if intent == "explain" and not state.get("halt"):
            accepted = allowed[:1]
        rows = await self.repo.questions_by_ids(accepted)
        problems = []
        reasons = state.get("reasons") or {}
        for question_id in accepted:
            question = rows.get(question_id)
            if question is None or question.is_visible != 1:
                continue
            method = (state.get("methods") or {}).get(question_id)
            if intent == "explain":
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
        if intent in {"preferences", "progress", "search_titles", "memory_read", "memory_clear"}:
            model_text = "已处理当前用户的查询或记忆请求"
            locked = None
        elif intent == "explain" and problems:
            shown = problems[0]
            model_text = f"讲解了展示题号 {shown['display_index']}（question_id={shown['id']}）"
            locked = shown["id"]
        else:
            model_text = reply
            locked = None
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
            practice_changes=state.get("practice_changes"),
            personal_changes=state.get("personal_changes"),
            clear_personal=state.get("clear_personal", False),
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
