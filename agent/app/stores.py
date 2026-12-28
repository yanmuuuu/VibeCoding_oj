from __future__ import annotations

import asyncio
from contextlib import contextmanager
from queue import LifoQueue
from functools import partial
from pathlib import Path

from .types import MethodView, Prefs, Profile, PublicQuestion, Round, SessionUser

_QUESTION_COLUMNS = """
id, display_index, title, description, input_format, output_format,
sample_input, sample_output, difficulty, time_limit, memory_limit, is_visible, updated_at
"""


def keyword_sql(term_count: int) -> str:
    likes = " OR ".join(["blob ILIKE %s"] * term_count) or "TRUE"
    return f"""
        SELECT question_id
        FROM (
            SELECT question_id, milvus_synced,
                   (title || ' ' || keywords || ' ' || method_summary) AS blob
            FROM question_profiles
            WHERE method_summary <> ''
              AND (%s = FALSE OR difficulty = %s)
              AND NOT (question_id = ANY(%s))
        ) AS candidates
        WHERE {likes}
        ORDER BY similarity(blob, %s) DESC, milvus_synced DESC, question_id
        LIMIT %s
    """


def _like(term: str) -> str:
    cleaned = term.replace("%", "").replace("_", "")
    return f"%{cleaned}%"


def like_contains(term: str) -> str:
    cleaned = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{cleaned}%"


def _public_ids(raw) -> list[int]:
    if not isinstance(raw, list):
        return []
    ids = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            continue
        ids.append(item)
    return ids


def _stamp(value) -> str:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat(sep=" ")
    return str(value)


def _question(row) -> PublicQuestion:
    return PublicQuestion(
        id=int(row[0]),
        display_index=int(row[1] or 0),
        title=row[2] or "",
        description=row[3] or "",
        input_format=row[4] or "",
        output_format=row[5] or "",
        sample_input=row[6] or "",
        sample_output=row[7] or "",
        difficulty=row[8] or "简单",
        time_limit=int(row[9] or 1),
        memory_limit=int(row[10] or 256),
        is_visible=int(row[11] or 0),
        updated_at=_stamp(row[12]),
    )


class MysqlStore:
    def __init__(self, settings, executor) -> None:
        self.settings = settings
        self.executor = executor

        # Slots include in-flight handshakes. None is a lazy connection.
        size = max(1, min(settings.db_workers, 6))
        self._slots = LifoQueue(size)
        for _ in range(size):
            self._slots.put(None)

    @contextmanager
    def _borrow(self):
        conn = self._slots.get(timeout=4)
        try:
            if conn is not None:
                try:
                    conn.ping(reconnect=False)
                except Exception:
                    self._close(conn)
                    conn = None
            if conn is None:
                conn = self._connect()
            yield conn
        except BaseException:
            self._close(conn)
            conn = None
            raise
        finally:
            self._slots.put_nowait(conn)

    @staticmethod
    def _close(conn):
        if conn is not None and conn.open:
            conn.close()

    def _connect(self):
        import pymysql

        return pymysql.connect(
            host=self.settings.mysql_host,
            port=self.settings.mysql_port,
            user=self.settings.mysql_user,
            password=self.settings.mysql_password,
            database=self.settings.mysql_database,
            charset="utf8mb4",
            connect_timeout=3, read_timeout=5, write_timeout=5,
            autocommit=True,
            cursorclass=pymysql.cursors.Cursor,
        )

    async def _call(self, fn, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.executor, partial(fn, *args))

    def _ping(self) -> bool:
        with self._borrow() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM agent_question_public LIMIT 0")
            return True

    async def ping(self) -> bool:
        try:
            return bool(await self._call(self._ping))
        except Exception:
            return False

    def _session(self, token: str):
        with self._borrow() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id, username, is_banned FROM agent_session_auth WHERE token=%s",
                    (token,),
                )
                row = cur.fetchone()
            if not row:
                return None
            return SessionUser(int(row[0]), row[1] or "", int(row[2] or 0))

    async def session(self, token: str):
        return await self._call(self._session, token)

    def _one(self, sql: str, params: tuple):
        with self._borrow() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                row = cur.fetchone()
            return _question(row) if row else None

    def _many(self, sql: str, params: tuple):
        with self._borrow() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return [_question(row) for row in cur.fetchall()]

    async def get_question(self, question_id: int):
        return await self._call(
            self._one,
            f"SELECT {_QUESTION_COLUMNS} FROM agent_question_public WHERE id=%s",
            (question_id,),
        )

    async def visible_by_display_index(self, display_index: int):
        return await self._call(
            self._many,
            f"SELECT {_QUESTION_COLUMNS} FROM agent_question_public WHERE is_visible=1 AND display_index=%s ORDER BY id ASC",
            (display_index,),
        )

    async def questions_by_ids(self, ids: list[int]):
        if not ids:
            return {}
        placeholders = ", ".join(["%s"] * len(ids))

        def run():
            return self._many(
                f"SELECT {_QUESTION_COLUMNS} FROM agent_question_public WHERE id IN ({placeholders})",
                tuple(int(item) for item in ids),
            )

        rows = await self._call(run)
        return {row.id: row for row in rows}

    async def all_questions(self):
        return await self._call(self._many, f"SELECT {_QUESTION_COLUMNS} FROM agent_question_public", ())

    async def search_titles(self, term):
        def run():
            with self._borrow() as conn, conn.cursor() as cur:
                cur.execute("""
                    SELECT display_index, title FROM agent_question_public
                    WHERE is_visible=1 AND LOCATE(%s, title)>0
                    ORDER BY display_index, id LIMIT 10
                """, (term,))
                return cur.fetchall()
        return await self._call(run)

    def _ac(self, user_id: int):
        with self._borrow() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT question_id FROM agent_submission_status WHERE user_id=%s AND status='AC'",
                    (user_id,),
                )
                return {int(row[0]) for row in cur.fetchall()}

    async def ac_ids(self, user_id: int):
        return await self._call(self._ac, user_id)


    async def progress(self, user_id: int):
        def run():
            with self._borrow() as conn, conn.cursor() as cur:
                cur.execute("""
                    SELECT COUNT(DISTINCT s.question_id),
                           COUNT(DISTINCT CASE WHEN s.status='AC' THEN s.question_id END)
                    FROM agent_submission_status s
                    JOIN agent_question_public q ON q.id=s.question_id
                    WHERE s.user_id=%s AND q.is_visible=1
                """, (user_id,))
                return tuple(map(int, cur.fetchone()))
        return await self._call(run)


class PgStore:
    def __init__(self, dsn: str, executor) -> None:
        self.dsn = dsn
        self.executor = executor

    def _connect(self):
        import psycopg

        return psycopg.connect(self.dsn)

    async def _call(self, fn, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.executor, partial(fn, *args))

    def ensure_schema(self) -> None:
        sql_path = Path(__file__).resolve().parents[1] / "sql" / "postgres.sql"
        script = sql_path.read_text(encoding="utf-8")
        with self._connect() as conn:
            conn.execute(script)
            conn.commit()

    def _ping(self) -> bool:
        with self._connect() as conn:
            conn.execute("SELECT 1 FROM question_profiles LIMIT 0")
        return True

    async def ping(self) -> bool:
        try:
            return bool(await self._call(self._ping))
        except Exception:
            return False

    def _profile_from(self, row) -> Profile:
        return Profile(
            question_id=row[0],
            display_index=row[1],
            title=row[2] or "",
            difficulty=row[3] or "",
            source_updated_at=_stamp(row[4]),
            method_summary=row[5] or "",
            keywords=row[6] or "",
            solution_summary=row[7] or "",
            content_hash=row[8] or "",
            milvus_synced=bool(row[9]),
        )

    def _get_profile(self, question_id: int):
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT question_id, display_index, title, difficulty, source_updated_at,
                       method_summary, keywords, solution_summary, content_hash, milvus_synced
                FROM question_profiles WHERE question_id=%s
                """,
                (question_id,),
            ).fetchone()
        return self._profile_from(row) if row else None

    async def get_profile(self, question_id: int):
        return await self._call(self._get_profile, question_id)

    async def methods(self, ids):
        if not ids:
            return {}

        def run():
            with self._connect() as conn:
                rows = conn.execute("""
                    SELECT question_id, display_index, title, difficulty,
                           method_summary, keywords, milvus_synced
                    FROM question_profiles WHERE question_id = ANY(%s)
                """, (list(ids),)).fetchall()
            return {row[0]: MethodView(*row) for row in rows}
        return await self._call(run)

    async def get_method(self, question_id: int):
        return (await self.methods([question_id])).get(question_id)

    def _get_solution(self, question_id: int) -> str:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT solution_summary FROM question_profiles WHERE question_id=%s",
                (question_id,),
            ).fetchone()
        return row[0] if row and row[0] else ""

    async def get_solution(self, question_id: int) -> str:
        return await self._call(self._get_solution, question_id)

    def _upsert(self, profile: Profile) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO question_profiles (
                    question_id, display_index, title, difficulty, source_updated_at,
                    method_summary, keywords, solution_summary, content_hash, milvus_synced
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (question_id) DO UPDATE SET
                    display_index=EXCLUDED.display_index,
                    title=EXCLUDED.title,
                    difficulty=EXCLUDED.difficulty,
                    source_updated_at=EXCLUDED.source_updated_at,
                    method_summary=EXCLUDED.method_summary,
                    keywords=EXCLUDED.keywords,
                    solution_summary=EXCLUDED.solution_summary,
                    content_hash=EXCLUDED.content_hash,
                    milvus_synced=EXCLUDED.milvus_synced,
                    updated_at=NOW()
                """,
                (
                    profile.question_id,
                    profile.display_index,
                    profile.title,
                    profile.difficulty,
                    profile.source_updated_at or None,
                    profile.method_summary,
                    profile.keywords,
                    profile.solution_summary,
                    profile.content_hash,
                    profile.milvus_synced,
                ),
            )
            conn.commit()

    async def upsert_profile(self, profile: Profile) -> None:
        await self._call(self._upsert, profile)

    def _update_meta(self, question_id, display_index, title, difficulty, source_updated_at) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE question_profiles
                SET display_index=%s, title=%s, difficulty=%s, source_updated_at=%s, updated_at=NOW()
                WHERE question_id=%s
                """,
                (display_index, title, difficulty, source_updated_at or None, question_id),
            )
            conn.commit()

    async def update_profile_meta(self, question_id, display_index, title, difficulty, source_updated_at) -> None:
        await self._call(self._update_meta, question_id, display_index, title, difficulty, source_updated_at)

    def _set_synced(self, question_id: int, synced: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE question_profiles SET milvus_synced=%s, updated_at=NOW() WHERE question_id=%s",
                (synced, question_id),
            )
            conn.commit()

    async def set_milvus_synced(self, question_id: int, synced: bool) -> None:
        await self._call(self._set_synced, question_id, synced)

    def _delete_profile(self, question_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM question_profiles WHERE question_id=%s", (question_id,))
            conn.commit()

    async def delete_profile(self, question_id: int) -> None:
        await self._call(self._delete_profile, question_id)

    def _profile_ids(self):
        with self._connect() as conn:
            rows = conn.execute("SELECT question_id FROM question_profiles").fetchall()
        return [int(row[0]) for row in rows]

    async def list_profile_ids(self):
        return await self._call(self._profile_ids)

    def _keyword(self, terms, query_text, difficulty, exclude_ids, limit):
        sql = keyword_sql(len(terms))
        params = [bool(difficulty), difficulty or "", list(exclude_ids)]
        params.extend(_like(term) for term in terms)
        params.extend([query_text, limit])
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [int(row[0]) for row in rows]

    async def keyword_search(self, terms, query_text, difficulty, exclude_ids, limit):
        return await self._call(self._keyword, list(terms), query_text, difficulty, set(exclude_ids), limit)

    def _pending_add(self, question_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_pending_deletes (question_id) VALUES (%s)
                ON CONFLICT (question_id) DO UPDATE SET failed_at=NOW()
                """,
                (question_id,),
            )
            conn.commit()

    def _pending_clear(self, question_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM agent_pending_deletes WHERE question_id=%s", (question_id,))
            conn.commit()

    def _pending_list(self):
        with self._connect() as conn:
            rows = conn.execute("SELECT question_id FROM agent_pending_deletes").fetchall()
        return [int(row[0]) for row in rows]

    async def add_pending(self, question_id: int) -> None:
        await self._call(self._pending_add, question_id)

    async def clear_pending(self, question_id: int) -> None:
        await self._call(self._pending_clear, question_id)

    async def list_pending(self):
        return await self._call(self._pending_list)

    def _create_conv(self, user_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "INSERT INTO agent_conversations (user_id) VALUES (%s) RETURNING id",
                (user_id,),
            ).fetchone()
            conn.commit()
        return int(row[0])

    async def create_conversation(self, user_id: int) -> int:
        return await self._call(self._create_conv, user_id)

    def _owns(self, conversation_id: int, user_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM agent_conversations WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            ).fetchone()
        return row is not None

    async def owns_conversation(self, conversation_id: int, user_id: int) -> bool:
        return await self._call(self._owns, conversation_id, user_id)

    def _list_conversations(self, user_id: int, query: str, limit: int):
        needle = (query or "").strip()
        sql = """
            SELECT c.id,
                   COALESCE(
                       (SELECT m.content_public
                        FROM agent_messages m
                        WHERE m.conversation_id = c.id AND m.role = 'user'
                        ORDER BY m.id ASC
                        LIMIT 1),
                       ''
                   ) AS title,
                   COALESCE(
                       (SELECT MAX(m.created_at)
                        FROM agent_messages m
                        WHERE m.conversation_id = c.id),
                       c.created_at
                   ) AS updated_at
            FROM agent_conversations c
            WHERE c.user_id = %s
              AND EXISTS (
                  SELECT 1 FROM agent_messages m
                  WHERE m.conversation_id = c.id AND m.role = 'user'
              )
        """
        params: list = [user_id]
        if needle:
            sql += """
              AND EXISTS (
                  SELECT 1 FROM agent_messages m
                  WHERE m.conversation_id = c.id
                    AND m.content_public ILIKE %s ESCAPE '\\'
              )
            """
            params.append(like_contains(needle))
        sql += " ORDER BY updated_at DESC, c.id DESC LIMIT %s"
        params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [
            {"id": int(row[0]), "title": row[1] or "", "updated_at": _stamp(row[2])}
            for row in rows
        ]

    async def list_conversations(self, user_id: int, query: str, limit: int):
        return await self._call(self._list_conversations, user_id, query, limit)

    def _turns(self, conversation_id: int, user_id: int):
        with self._connect() as conn:
            owned = conn.execute(
                "SELECT 1 FROM agent_conversations WHERE id=%s AND user_id=%s",
                (conversation_id, user_id),
            ).fetchone()
            if not owned:
                return None
            rows = conn.execute(
                """
                SELECT role, content_public, question_ids
                FROM agent_messages
                WHERE conversation_id=%s
                ORDER BY id ASC
                """,
                (conversation_id,),
            ).fetchall()
        turns = []
        pending = None
        for role, content, question_ids in rows:
            if role == "user":
                pending = content or ""
            elif role == "assistant" and pending is not None:
                turns.append(
                    {
                        "user": pending,
                        "reply": content or "",
                        "question_ids": _public_ids(question_ids),
                    }
                )
                pending = None
        return turns

    async def conversation_turns(self, conversation_id: int, user_id: int):
        return await self._call(self._turns, conversation_id, user_id)

    def _prefs(self, user_id: int) -> Prefs:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT default_difficulty, skip_solved, focus_topics FROM user_agent_prefs WHERE user_id=%s",
                (user_id,),
            ).fetchone()
        if not row:
            return Prefs(user_id=user_id)
        topics = row[2] if isinstance(row[2], list) else []
        return Prefs(user_id=user_id, default_difficulty=row[0] or "", skip_solved=bool(row[1]), focus_topics=list(topics))

    async def get_prefs(self, user_id: int) -> Prefs:
        return await self._call(self._prefs, user_id)

    def _delete_prefs(self, user_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM user_agent_prefs WHERE user_id=%s", (user_id,))
            conn.commit()

    async def delete_prefs(self, user_id: int) -> Prefs:
        await self._call(self._delete_prefs, user_id)
        return Prefs(user_id=user_id)

    def _rounds(self, conversation_id: int, limit: int):
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT role, content_for_model, intent, difficulty, skip_solved, question_ids
                FROM (
                    SELECT id, role, content_for_model, intent, difficulty, skip_solved, question_ids
                    FROM agent_messages
                    WHERE conversation_id=%s
                    ORDER BY id DESC
                    LIMIT %s
                ) AS recent
                ORDER BY id ASC
                """,
                (conversation_id, limit * 2),
            ).fetchall()
        rounds = []
        pending = None
        for role, content, intent, diff, skip, ids in rows:
            if role == "user":
                pending = content or ""
            elif role == "assistant" and pending is not None:
                rounds.append(Round(pending, content or "", intent or "", diff or "", bool(skip), tuple(_public_ids(ids))))
                pending = None
        return rounds[-limit:]

    async def recent_rounds(self, conversation_id: int, limit: int):
        return await self._call(self._rounds, conversation_id, limit)

    def _last_recommend(self, conversation_id: int):
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT question_ids FROM agent_messages
                WHERE conversation_id=%s AND role='assistant' AND intent='recommend'
                ORDER BY id DESC LIMIT 1
                """,
                (conversation_id,),
            ).fetchone()
        if not row or not row[0]:
            return []
        return [int(item) for item in row[0]]

    async def last_recommend_ids(self, conversation_id: int):
        return await self._call(self._last_recommend, conversation_id)

    def _last_locked(self, conversation_id: int):
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT locked_question_id FROM agent_messages
                WHERE conversation_id=%s AND role='assistant' AND intent IN ('explain','recommend')
                ORDER BY id DESC LIMIT 1
                """,
                (conversation_id,),
            ).fetchone()
        if not row:
            return None
        return int(row[0]) if row[0] is not None else None

    async def last_locked_id(self, conversation_id: int):
        return await self._call(self._last_locked, conversation_id)

    async def get_personal_prefs(self, user_id):
        def run():
            with self._connect() as conn:
                row = conn.execute("SELECT note, preferences FROM agent_memos WHERE user_id=%s", (user_id,)).fetchone()
                if not row:
                    return {}
                note, preferences = row
                return {**preferences, "legacy": note} if note else preferences
        return await self._call(run)

    def _commit(self, payload: dict) -> None:
        import json

        with self._connect() as conn:
            changes = payload.get("personal_changes")
            if payload.get("clear_personal"):
                conn.execute("DELETE FROM agent_memos WHERE user_id=%s", (payload["user_id"],))
            elif changes:
                conn.execute("""
                    INSERT INTO agent_memos(user_id, note, preferences) VALUES (%s, '', %s::jsonb)
                    ON CONFLICT(user_id) DO UPDATE SET
                        preferences = agent_memos.preferences || EXCLUDED.preferences
                """, (payload["user_id"], json.dumps(changes)))
            conn.execute(
                """
                INSERT INTO agent_messages (
                    conversation_id, role, content_public, content_for_model,
                    question_ids, display_indexes, intent
                ) VALUES (%s,'user',%s,%s,'[]'::jsonb,'[]'::jsonb,NULL)
                """,
                (payload["conversation_id"], payload["user_text"], payload["user_text"]),
            )
            conn.execute(
                """
                INSERT INTO agent_messages (
                    conversation_id, role, content_public, content_for_model,
                    question_ids, display_indexes, difficulty, skip_solved,
                    locked_question_id, intent
                ) VALUES (%s,'assistant',%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,%s)
                """,
                (
                    payload["conversation_id"],
                    payload["content_public"],
                    payload["content_for_model"],
                    json.dumps(payload["question_ids"]),
                    json.dumps(payload["display_indexes"]),
                    payload["difficulty"],
                    payload["skip_solved"],
                    payload["locked_question_id"],
                    payload["intent"],
                ),
            )
            conn.execute(
                """
                INSERT INTO agent_checkpoints (conversation_id, intent, candidate_ids, filters)
                VALUES (%s,%s,%s::jsonb,%s::jsonb)
                ON CONFLICT (conversation_id) DO UPDATE SET
                    intent=EXCLUDED.intent,
                    candidate_ids=EXCLUDED.candidate_ids,
                    filters=EXCLUDED.filters,
                    updated_at=NOW()
                """,
                (
                    payload["conversation_id"],
                    payload["intent"],
                    json.dumps(payload["candidate_ids"]),
                    json.dumps(payload["filters"]),
                ),
            )
            changes = payload.get("practice_changes")
            if changes:
                conn.execute(
                    """
                    INSERT INTO user_agent_prefs (user_id, default_difficulty, skip_solved, focus_topics)
                    VALUES (%s,%s,%s,%s::jsonb)
                    ON CONFLICT (user_id) DO UPDATE SET
                        default_difficulty=CASE WHEN %s THEN EXCLUDED.default_difficulty ELSE user_agent_prefs.default_difficulty END,
                        skip_solved=CASE WHEN %s THEN EXCLUDED.skip_solved ELSE user_agent_prefs.skip_solved END,
                        focus_topics=CASE WHEN %s THEN EXCLUDED.focus_topics ELSE user_agent_prefs.focus_topics END,
                        updated_at=NOW()
                    """,
                    (
                        payload["user_id"],
                        changes.get("default_difficulty", ""),
                        changes.get("skip_solved", False),
                        json.dumps(changes.get("focus_topics", [])),
                        "default_difficulty" in changes,
                        "skip_solved" in changes,
                        "focus_topics" in changes,
                    ),
                )
            conn.commit()

    async def commit_turn(self, **payload) -> None:
        await self._call(self._commit, payload)


class CompositeRepo:
    """MySQL 只读题目和登录，PostgreSQL 保存档案、对话和 checkpoint。"""

    def __init__(self, mysql: MysqlStore, pg: PgStore) -> None:
        self.mysql = mysql
        self.pg = pg

    async def get_personal_prefs(self, user_id):
        return await self.pg.get_personal_prefs(user_id)

    async def search_titles(self, term):
        return await self.mysql.search_titles(term)

    async def ping_mysql(self) -> bool:
        return await self.mysql.ping()

    async def ping_pg(self) -> bool:
        return await self.pg.ping()

    async def session(self, token: str):
        return await self.mysql.session(token)

    async def get_question(self, question_id: int):
        return await self.mysql.get_question(question_id)

    async def visible_by_display_index(self, display_index: int):
        return await self.mysql.visible_by_display_index(display_index)

    async def questions_by_ids(self, ids: list[int]):
        return await self.mysql.questions_by_ids(ids)

    async def all_questions(self):
        return await self.mysql.all_questions()

    async def ac_ids(self, user_id: int):
        return await self.mysql.ac_ids(user_id)

    async def methods(self, ids):
        return await self.pg.methods(ids)

    async def progress(self, user_id):
        return await self.mysql.progress(user_id)

    async def get_profile(self, question_id: int):
        return await self.pg.get_profile(question_id)

    async def get_method(self, question_id: int):
        return await self.pg.get_method(question_id)

    async def get_solution(self, question_id: int):
        return await self.pg.get_solution(question_id)

    async def upsert_profile(self, profile: Profile):
        await self.pg.upsert_profile(profile)

    async def update_profile_meta(self, question_id, display_index, title, difficulty, source_updated_at):
        await self.pg.update_profile_meta(question_id, display_index, title, difficulty, source_updated_at)

    async def set_milvus_synced(self, question_id: int, synced: bool):
        await self.pg.set_milvus_synced(question_id, synced)

    async def delete_profile(self, question_id: int):
        await self.pg.delete_profile(question_id)

    async def list_profile_ids(self):
        return await self.pg.list_profile_ids()

    async def keyword_search(self, terms, query_text, difficulty, exclude_ids, limit):
        return await self.pg.keyword_search(terms, query_text, difficulty, exclude_ids, limit)

    async def add_pending(self, question_id: int):
        await self.pg.add_pending(question_id)

    async def clear_pending(self, question_id: int):
        await self.pg.clear_pending(question_id)

    async def list_pending(self):
        return await self.pg.list_pending()

    async def create_conversation(self, user_id: int):
        return await self.pg.create_conversation(user_id)

    async def owns_conversation(self, conversation_id: int, user_id: int):
        return await self.pg.owns_conversation(conversation_id, user_id)

    async def list_conversations(self, user_id: int, query: str, limit: int):
        return await self.pg.list_conversations(user_id, query, limit)

    async def conversation_turns(self, conversation_id: int, user_id: int):
        return await self.pg.conversation_turns(conversation_id, user_id)

    async def get_prefs(self, user_id: int):
        return await self.pg.get_prefs(user_id)

    async def delete_prefs(self, user_id: int):
        return await self.pg.delete_prefs(user_id)

    async def recent_rounds(self, conversation_id: int, limit: int):
        return await self.pg.recent_rounds(conversation_id, limit)

    async def last_recommend_ids(self, conversation_id: int):
        return await self.pg.last_recommend_ids(conversation_id)

    async def last_locked_id(self, conversation_id: int):
        return await self.pg.last_locked_id(conversation_id)

    async def commit_turn(self, **payload):
        await self.pg.commit_turn(**payload)
