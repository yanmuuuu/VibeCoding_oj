from __future__ import annotations

import difflib
import math
from typing import Any

from .types import MethodView, Prefs, Profile, PublicQuestion, Round, SessionUser


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    na = math.sqrt(sum(a * a for a in left))
    nb = math.sqrt(sum(b * b for b in right))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class MemoryVectors:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.fail = False
        self.calls: list[dict[str, Any]] = []
        self.bias: dict[int, float] = {}
        self.up = True

    async def ping(self) -> bool:
        return self.up

    async def upsert(
        self,
        question_id: int,
        display_index: int,
        difficulty: str,
        embedding: list[float],
        method_text: str,
    ) -> None:
        if self.fail:
            raise RuntimeError("milvus")
        self.rows[question_id] = {
            "question_id": question_id,
            "display_index": display_index,
            "difficulty": difficulty,
            "embedding": list(embedding),
            "method_text": method_text,
        }

    async def delete(self, question_id: int) -> None:
        if self.fail:
            raise RuntimeError("milvus")
        self.rows.pop(question_id, None)

    async def search(
        self,
        embedding: list[float],
        limit: int,
        difficulty: str | None,
        exclude_ids: set[int],
    ) -> list[int]:
        ranked = []
        for question_id, row in self.rows.items():
            if difficulty and row["difficulty"] != difficulty:
                continue
            if question_id in exclude_ids:
                continue
            score = _cosine(embedding, row["embedding"]) + self.bias.get(question_id, 0.0)
            ranked.append((score, question_id))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        found = [question_id for _, question_id in ranked[:limit]]
        self.calls.append(
            {
                "limit": limit,
                "difficulty": difficulty,
                "exclude_ids": set(exclude_ids),
                "result": list(found),
            }
        )
        return found


class MemoryRepo:
    def __init__(self) -> None:
        self.users: dict[str, SessionUser] = {}
        self.personal_prefs = {}
        self.questions: dict[int, PublicQuestion] = {}
        self.profiles: dict[int, Profile] = {}
        self.submissions: list[tuple[int, int, str]] = []
        self.pending: set[int] = set()
        self.conversations: dict[int, int] = {}
        self.messages: dict[int, list[dict]] = {}
        self.activity: dict[int, int] = {}
        self._clock = 0
        self.prefs: dict[int, Prefs] = {}
        self.checkpoints: dict[int, dict] = {}
        self.audit: list[dict] = []
        self.solution_reads = 0
        self.keyword_calls: list[dict] = []
        self.fail_delete = False
        self.mysql_up = True
        self.pg_up = True
        self._next_conv = 1
        self._next_msg = 1

    async def ping_mysql(self) -> bool:
        return self.mysql_up

    async def ping_pg(self) -> bool:
        return self.pg_up

    async def session(self, token: str) -> SessionUser | None:
        return self.users.get(token)

    async def get_question(self, question_id: int) -> PublicQuestion | None:
        return self.questions.get(question_id)

    async def visible_by_display_index(self, display_index: int) -> list[PublicQuestion]:
        rows = [
            question
            for question in self.questions.values()
            if question.is_visible == 1 and question.display_index == display_index
        ]
        rows.sort(key=lambda question: question.id)
        return rows

    async def questions_by_ids(self, ids: list[int]) -> dict[int, PublicQuestion]:
        return {question_id: self.questions[question_id] for question_id in ids if question_id in self.questions}

    async def all_questions(self) -> list[PublicQuestion]:
        return list(self.questions.values())

    async def ac_ids(self, user_id: int) -> set[int]:
        return {question_id for owner, question_id, status in self.submissions if owner == user_id and status == "AC"}

    async def methods(self, ids):
        return {qid: await self.get_method(qid) for qid in ids if qid in self.profiles}

    async def progress(self, user_id):
        visible = {qid for qid, question in self.questions.items() if question.is_visible == 1}
        tried = {qid for owner, qid, _ in self.submissions if owner == user_id}
        return len(visible & tried), len(visible & await self.ac_ids(user_id))

    async def get_profile(self, question_id: int) -> Profile | None:
        return self.profiles.get(question_id)

    async def get_method(self, question_id: int) -> MethodView | None:
        profile = self.profiles.get(question_id)
        if profile is None:
            return None
        return MethodView(
            question_id=profile.question_id,
            display_index=profile.display_index,
            title=profile.title,
            difficulty=profile.difficulty,
            method_summary=profile.method_summary,
            keywords=profile.keywords,
            milvus_synced=profile.milvus_synced,
        )

    async def get_solution(self, question_id: int) -> str:
        self.solution_reads += 1
        profile = self.profiles.get(question_id)
        return profile.solution_summary if profile else ""

    async def upsert_profile(self, profile: Profile) -> None:
        self.profiles[profile.question_id] = profile

    async def update_profile_meta(
        self,
        question_id: int,
        display_index: int,
        title: str,
        difficulty: str,
        source_updated_at: str,
    ) -> None:
        profile = self.profiles[question_id]
        profile.display_index = display_index
        profile.title = title
        profile.difficulty = difficulty
        profile.source_updated_at = source_updated_at

    async def set_milvus_synced(self, question_id: int, synced: bool) -> None:
        self.profiles[question_id].milvus_synced = synced

    async def delete_profile(self, question_id: int) -> None:
        if self.fail_delete:
            raise RuntimeError("postgres")
        self.profiles.pop(question_id, None)

    async def list_profile_ids(self) -> list[int]:
        return list(self.profiles)

    async def keyword_search(
        self,
        terms: list[str],
        query_text: str,
        difficulty: str | None,
        exclude_ids: set[int],
        limit: int,
    ) -> list[int]:
        self.keyword_calls.append(
            {
                "terms": list(terms),
                "difficulty": difficulty,
                "exclude_ids": set(exclude_ids),
                "limit": limit,
            }
        )
        matched = []
        for profile in self.profiles.values():
            if not profile.method_summary.strip():
                continue
            if difficulty and profile.difficulty != difficulty:
                continue
            if profile.question_id in exclude_ids:
                continue
            blob = f"{profile.title} {profile.keywords} {profile.method_summary}"
            if terms and not any(term.lower() in blob.lower() for term in terms):
                continue
            score = difflib.SequenceMatcher(None, blob, query_text).ratio()
            matched.append((score, profile.question_id))
        matched.sort(key=lambda item: (-item[0], item[1]))
        return [question_id for _, question_id in matched[:limit]]

    async def add_pending(self, question_id: int) -> None:
        self.pending.add(question_id)

    async def clear_pending(self, question_id: int) -> None:
        self.pending.discard(question_id)

    async def list_pending(self) -> list[int]:
        return list(self.pending)

    def _touch(self, conversation_id: int) -> None:
        self._clock += 1
        self.activity[conversation_id] = self._clock

    async def create_conversation(self, user_id: int) -> int:
        conv_id = self._next_conv
        self._next_conv += 1
        self.conversations[conv_id] = user_id
        self.messages[conv_id] = []
        self._touch(conv_id)
        return conv_id

    async def owns_conversation(self, conversation_id: int, user_id: int) -> bool:
        return self.conversations.get(conversation_id) == user_id

    async def list_conversations(self, user_id: int, query: str, limit: int):
        needle = (query or "").strip().lower()
        found = []
        for conv_id, owner in self.conversations.items():
            if owner != user_id:
                continue
            messages = self.messages.get(conv_id) or []
            if not any(message.get("role") == "user" for message in messages):
                continue
            if needle and not any(needle in (message.get("content_public") or "").lower() for message in messages):
                continue
            title = ""
            for message in messages:
                if message.get("role") == "user" and (message.get("content_public") or "").strip():
                    title = message.get("content_public") or ""
                    break
            found.append(
                {
                    "id": conv_id,
                    "title": title,
                    "updated_at": "",
                    "activity": self.activity.get(conv_id, 0),
                }
            )
        found.sort(key=lambda item: (-item["activity"], -item["id"]))
        return [
            {"id": item["id"], "title": item["title"], "updated_at": item["updated_at"]}
            for item in found[:limit]
        ]

    async def conversation_turns(self, conversation_id: int, user_id: int):
        if self.conversations.get(conversation_id) != user_id:
            return None
        turns = []
        pending = None
        for message in self.messages.get(conversation_id, []):
            if message.get("role") == "user":
                pending = message.get("content_public") or ""
            elif message.get("role") == "assistant" and pending is not None:
                ids = []
                for item in message.get("question_ids") or []:
                    if isinstance(item, bool) or not isinstance(item, int):
                        continue
                    ids.append(item)
                turns.append({"user": pending, "reply": message.get("content_public") or "", "question_ids": ids})
                pending = None
        return turns

    async def get_prefs(self, user_id: int) -> Prefs:
        prefs = self.prefs.get(user_id)
        if prefs is None:
            return Prefs(user_id=user_id)
        return Prefs(
            user_id=user_id,
            default_difficulty=prefs.default_difficulty,
            skip_solved=prefs.skip_solved,
            focus_topics=list(prefs.focus_topics),
        )

    async def delete_prefs(self, user_id: int) -> Prefs:
        self.prefs.pop(user_id, None)
        return Prefs(user_id=user_id)

    async def recent_rounds(self, conversation_id: int, limit: int) -> list[Round]:
        rounds: list[Round] = []
        pending = None
        for message in self.messages.get(conversation_id, []):
            if message["role"] == "user":
                pending = message["content_for_model"]
            elif message["role"] == "assistant" and pending is not None:
                rounds.append(Round(
                    pending, message["content_for_model"], message.get("intent") or "",
                    message.get("difficulty") or "", bool(message.get("skip_solved")),
                    tuple(message.get("question_ids") or []),
                ))
                pending = None
        return rounds[-limit:]

    async def last_recommend_ids(self, conversation_id: int) -> list[int]:
        for message in reversed(self.messages.get(conversation_id, [])):
            if message["role"] == "assistant" and message.get("intent") == "recommend":
                return list(message.get("question_ids") or [])
        return []

    async def last_locked_id(self, conversation_id: int) -> int | None:
        for message in reversed(self.messages.get(conversation_id, [])):
            if message["role"] == "assistant" and message.get("intent") in {"explain", "recommend"}:
                return message.get("locked_question_id")
        return None

    async def get_personal_prefs(self, user_id):
        return dict(self.personal_prefs.get(user_id, {}))

    async def search_titles(self, term):
        return sorted((q.display_index, q.title) for q in self.questions.values()
                      if q.is_visible == 1 and term.casefold() in q.title.casefold())[:10]

    async def commit_turn(
        self,
        conversation_id: int,
        user_id: int,
        user_text: str,
        content_public: str,
        content_for_model: str,
        question_ids: list[int],
        display_indexes: list[int],
        difficulty: str,
        skip_solved: bool,
        locked_question_id: int | None,
        intent: str,
        candidate_ids: list[int],
        filters: dict,
        personal_changes: dict | None = None,
        clear_personal: bool = False,
        practice_changes: dict | None = None,
    ) -> None:
        if clear_personal:
            self.personal_prefs.pop(user_id, None)
        elif personal_changes:
            self.personal_prefs.setdefault(user_id, {}).update(personal_changes)
        self.messages.setdefault(conversation_id, [])
        self.messages[conversation_id].append(
            {
                "role": "user",
                "content_public": user_text,
                "content_for_model": user_text,
                "question_ids": [],
                "display_indexes": [],
                "locked_question_id": None,
                "intent": None,
            }
        )
        self.messages[conversation_id].append(
            {
                "role": "assistant",
                "content_public": content_public,
                "content_for_model": content_for_model,
                "question_ids": list(question_ids),
                "display_indexes": list(display_indexes),
                "difficulty": difficulty,
                "skip_solved": skip_solved,
                "locked_question_id": locked_question_id,
                "intent": intent,
            }
        )
        self.checkpoints[conversation_id] = {
            "intent": intent,
            "candidate_ids": list(candidate_ids),
            "filters": {
                "difficulty": filters.get("difficulty", ""),
                "skip_solved": bool(filters.get("skip_solved", False)),
            },
        }
        if practice_changes:
            prefs = self.prefs.setdefault(user_id, Prefs(user_id=user_id))
            for key, value in practice_changes.items():
                setattr(prefs, key, value)
        self._touch(conversation_id)
        self.audit.append({"conversation_id": conversation_id, "content_for_model": content_for_model})
