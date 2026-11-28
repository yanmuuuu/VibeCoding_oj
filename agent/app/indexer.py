from __future__ import annotations

import logging

from .hashing import content_hash
from .parsing import extract_json_object
from .prompts import public_fields, summary_messages
from .types import Profile, PublicQuestion

log = logging.getLogger("miooj.agent")
DISCLAIMER = "这是根据题面生成的讲法，不是站内标程，也不保证与判题数据一致"


class Indexer:
    def __init__(self, repo, vectors, chat, embedder) -> None:
        self.repo = repo
        self.vectors = vectors
        self.chat = chat
        self.embedder = embedder

    async def reindex(self, *, all_questions: bool = False, question_ids: list[int] | None = None) -> None:
        if all_questions:
            questions = await self.repo.all_questions()
            visible_ids = set()
            for question in questions:
                if question.is_visible == 1:
                    visible_ids.add(question.id)
                    await self.reindex_one(question.id)
                    await self.repo.clear_pending(question.id)
                else:
                    await self.delete_question(question.id)
            for question_id in await self.repo.list_profile_ids():
                if question_id not in visible_ids:
                    await self.delete_question(question_id)
            for question_id in await self.repo.list_pending():
                if question_id not in visible_ids:
                    await self.delete_question(question_id)
            return
        for question_id in question_ids or []:
            await self.reindex_one(question_id)

    async def reindex_one(self, question_id: int) -> None:
        question = await self.repo.get_question(question_id)
        if question is None or question.is_visible != 1:
            await self.delete_question(question_id)
            return
        digest = content_hash(question)
        profile = await self.repo.get_profile(question_id)
        if profile and profile.content_hash == digest and profile.method_summary.strip():
            meta_changed = (
                profile.display_index != question.display_index
                or profile.title != question.title
                or profile.difficulty != question.difficulty
            )
            needs_vector = meta_changed or not profile.milvus_synced
            await self.repo.update_profile_meta(
                question_id,
                question.display_index,
                question.title,
                question.difficulty,
                question.updated_at,
            )
            if needs_vector:
                await self._sync_vector(question, profile.method_summary)
            return
        try:
            method_summary, keywords, solution_summary = await self._summarize(question)
        except Exception:
            log.warning("summary failed question_id=%s", question_id)
            return
        await self.repo.upsert_profile(
            Profile(
                question_id=question.id,
                display_index=question.display_index,
                title=question.title,
                difficulty=question.difficulty,
                source_updated_at=question.updated_at,
                method_summary=method_summary,
                keywords=keywords,
                solution_summary=solution_summary,
                content_hash=digest,
                milvus_synced=False,
            )
        )
        await self._sync_vector(question, method_summary)

    async def delete_question(self, question_id: int) -> None:
        pg_ok = True
        vector_ok = True
        try:
            await self.repo.delete_profile(question_id)
        except Exception:
            pg_ok = False
            log.warning("profile delete failed question_id=%s", question_id)
        try:
            await self.vectors.delete(question_id)
        except Exception:
            vector_ok = False
            log.warning("vector delete failed question_id=%s", question_id)
        if pg_ok and vector_ok:
            await self.repo.clear_pending(question_id)
        else:
            await self.repo.add_pending(question_id)

    async def _summarize(self, question: PublicQuestion) -> tuple[str, str, str]:
        text = await self.chat.complete(summary_messages(public_fields(question)))
        data = extract_json_object(text)
        method_summary = str(data.get("method_summary") or "").strip()
        keywords = str(data.get("keywords") or "").strip()
        solution_summary = str(data.get("solution_summary") or "").strip()
        if not method_summary or not keywords or not solution_summary:
            raise ValueError("empty summary")
        if DISCLAIMER not in solution_summary:
            raise ValueError("disclaimer")
        if "#include" in method_summary or "#include" in solution_summary:
            raise ValueError("code")
        if "int main" in method_summary or "int main" in solution_summary:
            raise ValueError("code")
        return method_summary, keywords, solution_summary

    async def _sync_vector(self, question: PublicQuestion, method_summary: str) -> None:
        await self.repo.set_milvus_synced(question.id, False)
        try:
            embedding = await self.embedder.embed(method_summary)
            if len(embedding) != 1024:
                raise RuntimeError("dimensions")
            await self.vectors.upsert(
                question.id,
                question.display_index,
                question.difficulty,
                embedding,
                method_summary[:8000],
            )
        except Exception:
            log.warning("vector upsert failed question_id=%s", question.id)
            await self.repo.set_milvus_synced(question.id, False)
            return
        await self.repo.set_milvus_synced(question.id, True)
