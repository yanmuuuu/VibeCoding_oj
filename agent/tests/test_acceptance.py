from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport

from app.config import Settings
from app.constants import DISCLAIMER, HIDDEN
from app.engine import Engine
from app.hashing import content_hash
from app.httpapi import create_app, keys_match
from app.indexer import Indexer
from app.limiter import Limiter, RateLimiter
from app.memory import MemoryRepo, MemoryVectors
from app.parsing import keyword_terms, parse_message
from app.streaming import FenceFilter, ProtocolParser
from app.stores import keyword_sql, like_contains
from app.types import Prefs, Profile, PublicQuestion, SessionUser

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "SOLUTION_SENTINEL_9f3a"
STEPS = "先入队再分层弹出"
REFERENCE = "REFERENCE_CODE_SENTINEL"


def settings(**kwargs) -> Settings:
    base = Settings()
    for key, value in kwargs.items():
        setattr(base, key, value)
    base.agent_internal_key = kwargs.get("agent_internal_key", "test-key")
    return base


class FakeEmbed:
    def __init__(self):
        self.calls = []

    async def embed(self, text: str):
        self.calls.append(text)
        return [1.0] + [0.0] * 1023


class FakeRerank:
    def __init__(self, fn=None):
        self.docs = []
        self.queries = []
        self.fn = fn

    async def rerank(self, query, docs):
        self.queries.append(query)
        self.docs.append(list(docs))
        if self.fn:
            return self.fn(query, docs)
        return [sum(doc.count(ch) for ch in query) for doc in docs]


class FakeChat:
    def __init__(self, stream_fn=None):
        self.complete_calls = []
        self.stream_calls = []
        self.stream_fn = stream_fn or default_stream

    async def complete(self, messages):
        self.complete_calls.append(messages)
        text = messages[-1]["content"]
        predictions = {
            "我的偏好": {"intent": "preferences"},
            "我的刷题进度": {"intent": "progress"},
            "记住：叫我小雨": {"intent": "chitchat", "profile": {"nickname": "小雨"}},
            "清空长期记忆": {"intent": "memory_clear"},
            "查题名：雨": {"intent": "search_titles", "query": "雨"},
            "我最近在练二叉树，以后都跳过我做过的": {
                "intent": "chitchat", "practice": {"focus_topics": ["二叉树"], "skip_solved": True}},
            "以后都跳过我做过的，以后都看困难，我最近在练图论，推荐几道题": {
                "intent": "recommend", "practice": {"focus_topics": ["图论"], "skip_solved": True,
                                                      "default_difficulty": "困难"}},
        }
        if "只判断此句" in messages[0]["content"]:
            return '{"clear":true}'
        if text in predictions:
            return json.dumps(predictions[text], ensure_ascii=False)
        if "推荐" in text:
            intent = "recommend"
        elif any(token in text for token in ("讲", "怎么", "方法", "复杂度", "难度", "时间", "第", "#", "道")) or text.strip().isdigit():
            intent = "explain"
        else:
            intent = "chitchat"
        return json.dumps({"intent": intent}, ensure_ascii=False)

    async def stream(self, messages):
        self.stream_calls.append(messages)
        async for chunk in self.stream_fn(messages):
            yield chunk


async def default_stream(messages):
    blob = "\n".join(item["content"] for item in messages)
    ids = []
    for raw in re.findall(r'"question_id":\s*(\d+)', blob):
        number = int(raw)
        if number not in ids:
            ids.append(number)
    reasons = {str(number): "BFS 层序遍历" for number in ids}
    if not ids:
        for summary in re.findall(r'"method_summary":\s*"([^"\\]*)"', blob):
            if "BFS" in summary or "层序" in summary:
                reasons = {"1": "BFS 层序遍历"}
    line = json.dumps({"question_ids": ids, "reasons": reasons}, ensure_ascii=False)
    text = f"@@IDS {line}\n\n从题库里挑了这些题。"
    if '"solution_summary"' in blob:
        text += "\n@@FIELD explanation\n" + STEPS + "。这不是标程。"
    for index in range(0, len(text), 18):
        yield text[index : index + 18]
        await asyncio.sleep(0)


class ScriptChat:
    def __init__(self, text):
        self.text = text
        self.calls = []

    async def complete(self, messages):
        self.calls.append(messages)
        if callable(self.text):
            return self.text(messages)
        return self.text


def question(qid, display, title, difficulty="中等", visible=1, description="计算一棵树") -> PublicQuestion:
    return PublicQuestion(
        id=qid,
        display_index=display,
        title=title,
        description=description,
        difficulty=difficulty,
        is_visible=visible,
        updated_at="2026-01-01 00:00:00",
        time_limit=1,
        memory_limit=256,
    )


def add_ready(repo, vectors, q: PublicQuestion, method: str, keywords: str, solution: str | None = None):
    repo.questions[q.id] = q
    repo.profiles[q.id] = Profile(
        question_id=q.id,
        display_index=q.display_index,
        title=q.title,
        difficulty=q.difficulty,
        source_updated_at=q.updated_at,
        method_summary=method,
        keywords=keywords,
        solution_summary=solution if solution is not None else STEPS + "。" + DISCLAIMER + SENTINEL,
        content_hash="hash",
        milvus_synced=True,
    )
    vectors.rows[q.id] = {
        "question_id": q.id,
        "display_index": q.display_index,
        "difficulty": q.difficulty,
        "embedding": [1.0] + [0.0] * 1023,
        "method_text": "MILVUS_ONLY_" + method,
    }


def bundle(**kwargs):
    cfg = settings(**kwargs)
    repo = MemoryRepo()
    repo.users["alpha"] = SessionUser(1, "alpha", 0)
    repo.users["beta"] = SessionUser(2, "beta", 0)
    repo.users["banned"] = SessionUser(3, "banned", 1)
    vectors = MemoryVectors()
    chat = FakeChat()
    embedder = FakeEmbed()
    reranker = FakeRerank()
    engine = Engine(repo, vectors, chat, embedder, reranker, cfg)
    indexer = Indexer(repo, vectors, ScriptChat(""), embedder)
    limiter = Limiter(cfg.max_inflight, cfg.queue_wait_seconds)
    rate = RateLimiter(cfg.rate_limit_per_minute)
    app = create_app(cfg, repo, vectors, engine, indexer, limiter, rate)
    return cfg, repo, vectors, chat, embedder, reranker, engine, indexer, app


async def run_turn(engine, repo, user_id, message, conv=None, **flags):
    if conv is None:
        conv = await repo.create_conversation(user_id)
    events = []
    async for item in engine.events(
        user_id=user_id,
        conversation_id=conv,
        message=message,
        difficulty_set=flags.get("difficulty_set", False),
        difficulty_value=flags.get("difficulty_value", ""),
        skip_set=flags.get("skip_set", False),
        skip_value=flags.get("skip_value", False),
    ):
        events.append(item)
    return conv, events


def done_of(events):
    return [data for kind, data in events if kind == "done"][-1]


def deltas(events, field=None):
    out = []
    for kind, data in events:
        if kind != "delta":
            continue
        if field is None or data["field"] == field:
            out.append(data)
    return out


@pytest.fixture
def world():
    return bundle()


def test_hash_ignores_limits_and_display_index():
    left = question(1, 0, "树")
    right = question(1, 9, "树")
    right.time_limit = 9
    right.memory_limit = 9
    assert content_hash(left) == content_hash(right)
    changed = question(1, 0, "另一题")
    assert content_hash(left) != content_hash(changed)
    swapped = question(1, 0, left.description)
    swapped.description = left.title
    assert content_hash(left) != content_hash(swapped)


def test_parse_references_and_prefs():
    parsed = parse_message("讲一下 #/problems/12 ，再看第 11 题和第二道")
    assert parsed.question_ids == [12]
    assert parsed.display_indexes == [11]
    assert parsed.ordinals == [2]
    assert parse_message("11").bare_number == 11
    assert parse_message("#4").display_indexes == [4]
    persistent = parse_message("以后都跳过我做过的，我最近在练二叉树和动态规划")
    assert persistent.persist_skip is True
    assert persistent.persist_topics == ["二叉树", "动态规划"]
    once = parse_message("这次来点困难的，跳过我做过的")
    assert once.persist_difficulty is None
    assert once.difficulty == "困难"
    assert once.skip is True
    assert once.persist_skip is None
    long_topic = "二叉树动态规划贪心分治最短路模拟题"
    topics = parse_message("我最近在练" + long_topic)
    assert topics.persist_topics[0] == long_topic[:16]
    assert len(topics.persist_topics[0]) == 16
    many = parse_message("我最近在练甲、乙、丙、丁、戊、己")
    assert len(many.persist_topics) == 5
    assert keyword_terms("推荐几道二叉树的题", []) == ["二叉树"]
    assert keyword_terms("推荐几道题", ["二叉树"]) == ["二叉树"]


@pytest.mark.parametrize("separator", [" ", "\n", "\r\n"])
def test_stream_filters_split_chunks(separator):
    parser = ProtocolParser()
    raw = '@@IDS {"question_ids":[12],"reasons":{"12":"BFS 层序遍历"}}\n\n你好'
    raw = raw.replace("@@IDS ", "@@IDS" + separator)
    pieces = []
    for char in raw:
        pieces.extend(parser.feed(char))
    pieces.extend(parser.finish())
    visible = "".join(text for _, text in pieces)
    assert parser.question_ids == [12]
    assert "@@IDS" not in visible
    assert "你好" in visible
    fence = FenceFilter()
    code = "看这里```cpp\n#include <bits/stdc++.h>\nint main(){return 0;}\n```结束"
    out = []
    for index in range(0, len(code), 5):
        out.extend(fence.feed(code[index : index + 5]))
    out.extend(fence.finish())
    merged = "".join(out)
    assert "#include" not in merged
    assert "int main" not in merged
    assert "这里只讲步骤，不提供可提交代码" in merged
    assert "看这里" in merged and "结束" in merged
    plain = FenceFilter()
    kept = "".join(plain.feed("```\nprint(1)\n```") + plain.finish())
    assert "print(1)" in kept


def test_history_search_escapes_like_wildcards():
    assert like_contains("100%_a\\b") == "%100\\%\\_a\\\\b%"


def test_keyword_sql_excludes_before_limit():
    sql = keyword_sql(2)
    assert sql.rfind("LIMIT") > sql.rfind("ANY")
    assert "milvus_synced" in sql
    view = (ROOT / "server/db/migrate_agent.sql").read_text(encoding="utf-8")
    for name in ("reference_code", "password_hash", "input_data", "detail_json", "compile_error"):
        assert name not in view


def test_nginx_does_not_publish_internal():
    for name in ("nginx-vibeoj.conf.template", "nginx-vibeoj-ssl.conf.template"):
        text = (ROOT / "deploy" / name).read_text(encoding="utf-8")
        assert "location = /api/agent/health" in text
        assert "location = /api/agent/chat" in text
        assert "location = /api/agent/prefs" in text
        assert "location /api/agent/conversations" in text
        assert "proxy_buffering off" in text
        assert "/internal" not in text
        timeout = int(re.search(r"proxy_read_timeout\s+(\d+)s", text).group(1))
        cfg = Settings()
        assert timeout > cfg.chat_timeout + cfg.embed_timeout + cfg.rerank_timeout


def test_defaults_and_key_compare():
    cfg = Settings()
    assert cfg.max_inflight == 20
    assert cfg.recall_limit == 20
    assert cfg.rerank_top_n == 5
    assert cfg.queue_wait_seconds == 5
    assert cfg.agent_host == "127.0.0.1"
    assert cfg.embedding_dimensions == 1024
    assert keys_match("same", "same")
    assert not keys_match("", "same")
    assert not keys_match("nope", "same")
    assert not keys_match("same", "")


@pytest.mark.asyncio
async def test_recommend_cards_order_and_no_solution(world):
    _, repo, vectors, chat, embedder, reranker, engine, _, _ = world
    method = "题型：二叉树。可用方法：BFS 层序遍历，也可以 DFS。"
    add_ready(repo, vectors, question(12, 11, "二叉树的层序遍历"), method, "二叉树 BFS 层序遍历")
    add_ready(
        repo,
        vectors,
        question(13, 4, "隐藏题", visible=0),
        "题型：二叉树。可用方法：BFS 层序遍历",
        "二叉树",
    )
    repo.questions[13].title = "隐藏题不应该出现"
    conv, events = await run_turn(engine, repo, 1, "推荐几道二叉树的题")
    kinds = [kind for kind, _ in events]
    assert kinds[0] == "meta"
    assert events[0][1]["intent"] == "recommend"
    assert "delta" in kinds
    assert kinds[-1] == "done"
    body = done_of(events)
    assert "explanation" not in body
    assert "solution_summary" not in body
    assert len(body["problems"]) == 1
    card = body["problems"][0]
    assert card["id"] == 12
    assert card["display_index"] == 11
    assert card["href"] == "#/problems/12"
    assert card["reason"] in method
    assert SENTINEL not in json.dumps(body, ensure_ascii=False)
    assert all(item["field"] == "reply" for item in deltas(events))
    assert SENTINEL not in "".join(item["text"] for item in deltas(events))
    assert "隐藏题不应该出现" not in json.dumps(events, ensure_ascii=False)
    assert embedder.calls[0] == "推荐几道二叉树的题"
    assert not embedder.calls[0].startswith("query:")
    blob = json.dumps(reranker.docs, ensure_ascii=False)
    assert SENTINEL not in blob
    assert "MILVUS_ONLY_" not in blob
    assert REFERENCE not in blob
    assert repo.solution_reads == 0
    checkpoint = json.dumps(repo.checkpoints[conv], ensure_ascii=False)
    assert SENTINEL not in checkpoint
    assert STEPS not in checkpoint


@pytest.mark.asyncio
async def test_rerank_demotes_vector_leader(world):
    cfg, repo, vectors, chat, _, reranker, engine, _, _ = world
    cfg.rerank_top_n = 1
    add_ready(repo, vectors, question(1, 0, "城市道路"), "题型：图论。可用方法：Dijkstra 最短路。", "图论 最短路")
    add_ready(repo, vectors, question(2, 1, "层序遍历"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树 BFS")
    vectors.bias[1] = 50

    async def keyword(terms, query_text, difficulty, exclude_ids, limit):
        repo.keyword_calls.append(
            {"terms": list(terms), "difficulty": difficulty, "exclude_ids": set(exclude_ids), "limit": limit}
        )
        return [1, 2]

    repo.keyword_search = keyword
    _, events = await run_turn(engine, repo, 1, "推荐二叉树")
    assert vectors.calls[0]["result"][0] == 1
    assert done_of(events)["problems"][0]["id"] == 2
    assert done_of(events)["problems"][0]["reason"] in repo.profiles[2].method_summary


@pytest.mark.asyncio
async def test_skip_ac_before_limit_and_explain_still_works(world):
    _, repo, vectors, _, _, _, engine, _, _ = world
    for index in range(25):
        add_ready(
            repo,
            vectors,
            question(index + 1, index, f"题{index}", "中等" if index < 20 else "困难"),
            "题型：模拟。可用方法：枚举。",
            "模拟 枚举",
        )
    ac = set(range(1, 11))
    for qid in ac:
        repo.submissions.append((1, qid, "AC"))
    repo.submissions.append((2, 11, "AC"))
    vectors.bias = {qid: 100 for qid in ac}
    repo.prefs[1] = Prefs(user_id=1, skip_solved=True)
    _, events = await run_turn(engine, repo, 1, "推荐几道题")
    assert vectors.calls[0]["limit"] == 20
    assert ac <= vectors.calls[0]["exclude_ids"]
    assert 11 not in vectors.calls[0]["exclude_ids"]
    assert repo.keyword_calls[0]["limit"] == 20
    assert ac <= repo.keyword_calls[0]["exclude_ids"]
    returned = {item["id"] for item in done_of(events)["problems"]}
    assert returned.isdisjoint(ac)
    _, explained = await run_turn(engine, repo, 1, "讲一下第 0 题怎么做")
    body = done_of(explained)
    assert body["intent"] == "explain"
    assert body["problems"][0]["id"] == 1
    assert "explanation" in body
    assert "标程" in body["explanation"]


@pytest.mark.asyncio
async def test_skip_request_overrides_pref(world):
    _, repo, vectors, _, _, _, engine, _, _ = world
    add_ready(repo, vectors, question(1, 0, "树"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树 BFS")
    repo.submissions.append((1, 1, "AC"))
    repo.prefs[1] = Prefs(user_id=1, skip_solved=True, default_difficulty="中等")
    await run_turn(engine, repo, 1, "推荐二叉树", skip_set=True, skip_value=False)
    assert 1 not in vectors.calls[-1]["exclude_ids"]
    _, again = await run_turn(engine, repo, 1, "推荐二叉树")
    assert 1 in vectors.calls[-1]["exclude_ids"]
    assert done_of(again)["problems"] == []
    _, hard = await run_turn(
        engine, repo, 1, "这次来点困难的，推荐二叉树", difficulty_set=True, difficulty_value="简单"
    )
    assert vectors.calls[-1]["difficulty"] == "困难"
    assert repo.prefs[1].default_difficulty == "中等"
    _, unlimited = await run_turn(
        engine, repo, 1, "推荐二叉树", difficulty_set=True, difficulty_value="", skip_set=True, skip_value=False
    )
    assert vectors.calls[-1]["difficulty"] is None
    _, saved = await run_turn(engine, repo, 1, "以后都跳过我做过的，以后都看困难，我最近在练图论，推荐几道题")
    assert done_of(saved)["intent"] == "recommend"
    assert repo.prefs[1].skip_solved is True
    assert repo.prefs[1].default_difficulty == "困难"
    assert repo.prefs[1].focus_topics == ["图论"]


@pytest.mark.asyncio
async def test_ordinal_and_missing_list(world):
    _, repo, vectors, _, embedder, _, engine, _, _ = world
    for qid, display, title in ((10, 0, "甲"), (12, 1, "乙"), (15, 2, "丙")):
        add_ready(repo, vectors, question(qid, display, title), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树")
    conv = await repo.create_conversation(1)
    repo.messages[conv] = [
        {
            "role": "user",
            "content_public": "推荐",
            "content_for_model": "推荐",
            "question_ids": [],
            "intent": None,
            "locked_question_id": None,
        },
        {
            "role": "assistant",
            "content_public": "这些",
            "content_for_model": "这些",
            "question_ids": [10, 12, 15],
            "intent": "recommend",
            "locked_question_id": None,
        },
    ]
    _, events = await run_turn(engine, repo, 1, "讲一下第二道", conv=conv)
    body = done_of(events)
    assert body["problems"][0]["id"] == 12
    assert body["problems"][0]["href"] == "#/problems/12"
    before = len(embedder.calls)
    _, missing = await run_turn(engine, repo, 1, "讲一下第二道")
    assert HIDDEN not in done_of(missing)["reply"]
    assert "展示题号" in done_of(missing)["reply"]
    assert done_of(missing)["problems"] == []
    assert len(embedder.calls) == before


@pytest.mark.asyncio
async def test_drop_display_index_and_forged_id(world):
    _, repo, vectors, chat, _, _, engine, _, _ = world
    add_ready(repo, vectors, question(12, 11, "层序"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树 BFS")

    async def wrong_ids(messages):
        yield '@@IDS {"question_ids":[11,12,999],"reasons":{"12":"BFS 层序遍历"}}\n\n就这一道。'

    chat.stream_fn = wrong_ids
    _, events = await run_turn(engine, repo, 1, "推荐二叉树")
    assert [item["id"] for item in done_of(events)["problems"]] == [12]


@pytest.mark.asyncio
async def test_hidden_ambiguous_and_absent_method(world):
    _, repo, vectors, chat, _, _, engine, _, _ = world
    hidden = question(5, 7, "秘密标题", visible=0)
    repo.questions[5] = hidden
    add_ready(repo, vectors, question(8, 7, "公开甲"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树")
    add_ready(repo, vectors, question(9, 7, "公开乙"), "题型：二叉树。可用方法：DFS。", "二叉树")
    _, ambiguous = await run_turn(engine, repo, 1, "讲一下第 7 题怎么做")
    reply = done_of(ambiguous)["reply"]
    assert "公开甲" in reply and "公开乙" in reply
    assert "秘密标题" not in reply
    assert done_of(ambiguous)["problems"] == []
    assert repo.solution_reads == 0
    _, missing = await run_turn(engine, repo, 1, "讲一下第 99 题怎么做")
    assert done_of(missing)["reply"] == HIDDEN
    assert "秘密" not in done_of(missing)["reply"]
    _, named = await run_turn(engine, repo, 1, "推荐第 99 题，再推荐二叉树")
    assert HIDDEN in done_of(named)["reply"]
    assert "秘密标题" not in json.dumps(named, ensure_ascii=False)

    async def bad_method(messages):
        yield '@@IDS {"question_ids":[21],"reasons":{"21":"BFS 层序遍历"}}\n\n按笔记说。\n@@FIELD explanation\n可以用分治来做。然后 BFS 层序遍历。这不是标程。'

    chat.stream_fn = bad_method
    _, explained = await run_turn(engine, repo, 1, "第 7 题用分治怎么做")
    # 第 7 题 is ambiguous, so this halts. Use a unique display index instead.
    add_ready(repo, vectors, question(21, 21, "唯一"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树 BFS")
    _, explained = await run_turn(engine, repo, 1, "第 21 题用分治怎么做")
    text = done_of(explained)["explanation"]
    assert "没有这种方法" in text
    assert "分治" not in text
    assert "BFS" in text or "层序" in text
    assert "标程" in text


@pytest.mark.asyncio
async def test_explain_fence_and_later_prompt_has_no_steps(world):
    _, repo, vectors, chat, _, _, engine, _, _ = world
    method = "题型：二叉树。可用方法：BFS 层序遍历。"
    add_ready(repo, vectors, question(12, 11, "层序"), method, "二叉树 BFS")

    async def rich(messages):
        yield (
            '@@IDS {"question_ids":[12],"reasons":{"12":"BFS 层序遍历"}}\n\n'
            "按笔记讲。\n@@FIELD explanation\n"
            + STEPS
            + "。\n```cpp\n#include <iostream>\nint main(){return 0;}\n```\n"
        )

    chat.stream_fn = rich
    conv, events = await run_turn(engine, repo, 1, "讲一下第 11 题怎么做")
    body = done_of(events)
    assert STEPS in body["explanation"]
    assert "标程" in body["explanation"]
    visible = "".join(item["text"] for item in deltas(events))
    assert "#include" not in visible
    assert "int main" not in visible
    assert "这里只讲步骤，不提供可提交代码" in visible
    assert repo.audit[-1]["content_for_model"] == "讲解了展示题号 11（question_id=12）"
    assert STEPS not in repo.audit[-1]["content_for_model"]
    assert SENTINEL not in json.dumps(repo.checkpoints[conv], ensure_ascii=False)
    _, follow = await run_turn(engine, repo, 1, "再推荐一道二叉树题", conv=conv)
    prompt = json.dumps(chat.stream_calls[-1], ensure_ascii=False)
    assert STEPS not in prompt
    assert SENTINEL not in prompt
    assert "int main" not in prompt
    assert "讲解了展示题号 11（question_id=12）" in prompt
    assert SENTINEL not in json.dumps(done_of(follow), ensure_ascii=False)
    public = repo.messages[conv][1]["content_public"]
    assert STEPS in public
    assert public != repo.messages[conv][1]["content_for_model"]


@pytest.mark.asyncio
async def test_public_question_does_not_read_solution(world):
    _, repo, vectors, chat, _, _, engine, _, _ = world
    add_ready(repo, vectors, question(12, 11, "层序", description="给出一棵二叉树"), "题型：二叉树。可用方法：BFS。", "二叉树")
    reads = repo.solution_reads
    _, events = await run_turn(engine, repo, 1, "第 11 题的时间限制是多少")
    body = done_of(events)
    assert "explanation" not in body
    assert repo.solution_reads == reads
    prompt = json.dumps(chat.stream_calls[-1], ensure_ascii=False)
    assert SENTINEL not in prompt
    assert "solution_summary" not in prompt
    assert "给出一棵二叉树" in prompt


@pytest.mark.asyncio
async def test_disconnect_does_not_save_partial(world):
    _, repo, _, chat, _, _, engine, _, _ = world
    add_ready(repo, vectors_of(world), question(12, 11, "层序"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树")
    gate = asyncio.Event()

    async def slow(messages):
        yield '@@IDS {"question_ids":[],"reasons":{}}\n\n'
        yield "半截正文" * 8
        await gate.wait()

    chat.stream_fn = slow
    conv = await repo.create_conversation(1)

    async def consume():
        async for kind, data in engine.events(
            user_id=1,
            conversation_id=conv,
            message="推荐二叉树",
            difficulty_set=False,
            difficulty_value="",
            skip_set=False,
            skip_value=False,
        ):
            if kind == "delta" and "半截正文" in data.get("text", ""):
                break

    await asyncio.wait_for(consume(), timeout=2)
    assert repo.messages[conv] == []
    gate.set()
    chat.stream_fn = default_stream
    _, follow = await run_turn(engine, repo, 1, "推荐二叉树", conv=conv)
    prompt = json.dumps(chat.stream_calls[-1], ensure_ascii=False)
    assert "半截正文" not in prompt
    assert done_of(follow)["intent"] == "recommend"


def vectors_of(world):
    return world[2]


@pytest.mark.asyncio
async def test_two_users_do_not_mix(world):
    cfg, repo, vectors, _, _, _, engine, _, _ = world
    cfg.rerank_top_n = 1
    add_ready(repo, vectors, question(12, 11, "二叉树题"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树 BFS")
    add_ready(repo, vectors, question(18, 3, "图论题"), "题型：图论。可用方法：Dijkstra 最短路。", "图论 最短路")

    async def ask(user_id, message):
        return await run_turn(engine, repo, user_id, message)

    (_, left), (_, right) = await asyncio.gather(ask(1, "推荐二叉树"), ask(2, "推荐最短路"))
    assert done_of(left)["conversation_id"] != done_of(right)["conversation_id"]
    assert done_of(left)["problems"][0]["id"] == 12
    assert done_of(right)["problems"][0]["id"] == 18


@pytest.mark.asyncio
async def test_history_keeps_eight_rounds_of_model_text(world):
    _, repo, vectors, chat, _, _, engine, _, _ = world
    add_ready(repo, vectors, question(12, 11, "层序"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树")
    conv = await repo.create_conversation(1)
    repo.messages[conv] = []
    for index in range(10):
        repo.messages[conv].append(
            {
                "role": "user",
                "content_public": f"用户{index}",
                "content_for_model": f"用户{index}",
                "question_ids": [],
                "intent": None,
                "locked_question_id": None,
            }
        )
        repo.messages[conv].append(
            {
                "role": "assistant",
                "content_public": f"公开步骤{index}{STEPS}",
                "content_for_model": f"占位{index}",
                "question_ids": [],
                "intent": "explain",
                "locked_question_id": None,
            }
        )
    await run_turn(engine, repo, 1, "推荐二叉树", conv=conv)
    prompt = json.dumps(chat.stream_calls[-1], ensure_ascii=False)
    assert "占位0" not in prompt and "占位1" not in prompt
    assert "占位2" in prompt and "占位9" in prompt
    assert STEPS not in prompt
    assert "公开步骤" not in prompt


@pytest.mark.asyncio
async def test_indexer_hash_sync_delete_and_rebuild():
    repo = MemoryRepo()
    vectors = MemoryVectors()
    embedder = FakeEmbed()
    good = json.dumps(
        {
            "method_summary": "题型：二叉树。可用方法：BFS 层序遍历。",
            "keywords": "二叉树 BFS",
            "solution_summary": STEPS + "。" + DISCLAIMER,
        },
        ensure_ascii=False,
    )
    chat = ScriptChat(good)
    indexer = Indexer(repo, vectors, chat, embedder)
    q = question(4, 3, "层序")
    repo.questions[4] = q
    await indexer.reindex_one(4)
    assert len(chat.calls) == 1
    assert embedder.calls == ["题型：二叉树。可用方法：BFS 层序遍历。"]
    assert repo.profiles[4].milvus_synced is True
    await indexer.reindex_one(4)
    assert len(chat.calls) == 1
    assert len(embedder.calls) == 1
    repo.profiles[4].milvus_synced = False
    vectors.rows.pop(4, None)
    await indexer.reindex_one(4)
    assert len(chat.calls) == 1
    assert len(embedder.calls) == 2
    assert repo.profiles[4].milvus_synced is True
    q.display_index = 8
    await indexer.reindex_one(4)
    assert len(chat.calls) == 1
    assert repo.profiles[4].display_index == 8
    assert vectors.rows[4]["display_index"] == 8
    assert content_hash(q) == repo.profiles[4].content_hash
    old_hash = repo.profiles[4].content_hash
    old_title = repo.profiles[4].title
    q.title = "改了题面"
    chat.text = "不是 json"
    await indexer.reindex_one(4)
    assert repo.profiles[4].content_hash == old_hash
    assert repo.profiles[4].title == old_title
    chat.text = good
    fresh = question(9, 1, "新题")
    repo.questions[9] = fresh
    chat.text = "坏的"
    await indexer.reindex_one(9)
    assert 9 not in repo.profiles
    chat.text = good
    vectors.fail = True
    await indexer.reindex_one(9)
    assert repo.profiles[9].milvus_synced is False
    assert 9 not in vectors.rows
    vectors.fail = False
    calls = len(chat.calls)
    await indexer.reindex_one(9)
    assert len(chat.calls) == calls
    assert repo.profiles[9].milvus_synced is True
    q.is_visible = 0
    await indexer.reindex_one(4)
    assert 4 not in repo.profiles
    assert 4 not in vectors.rows
    add_ready(repo, vectors, question(30, 1, "残留"), "题型：模拟。可用方法：枚举。", "模拟")
    repo.questions.pop(30)
    await indexer.reindex(all_questions=True)
    assert 30 not in repo.profiles
    assert 30 not in vectors.rows
    add_ready(repo, vectors, question(31, 2, "待删"), "题型：模拟。可用方法：枚举。", "模拟")
    vectors.fail = True
    await indexer.delete_question(31)
    assert 31 not in repo.profiles
    assert 31 in vectors.rows
    assert 31 in repo.pending
    vectors.fail = False
    repo.questions.pop(31, None)
    await indexer.reindex(all_questions=True)
    assert 31 not in vectors.rows
    assert 31 not in repo.pending


@pytest.mark.asyncio
async def test_http_auth_prefs_sse_and_internal():
    cfg, repo, vectors, _, _, _, _, indexer, app = bundle(rate_limit_per_minute=2, queue_wait_seconds=0.2, max_inflight=20)
    add_ready(repo, vectors, question(12, 11, "层序"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树 BFS")
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        health = await client.get("/api/agent/health")
        assert health.status_code == 200
        assert set(health.json()) == {"ok", "mysql", "postgres", "milvus"}
        assert health.json()["ok"] is True
        denied = await client.post("/api/agent/chat", json={"message": "推荐二叉树"})
        assert denied.status_code == 401
        prefs = await client.get("/api/agent/prefs")
        assert prefs.status_code == 401
        banned = await client.post("/api/agent/chat", json={"message": "推荐"}, cookies={"token": "banned"})
        assert banned.status_code == 401
        assert banned.json() == denied.json()
        empty = await client.get("/api/agent/prefs", cookies={"token": "alpha"})
        assert empty.json() == {"default_difficulty": "", "skip_solved": False, "focus_topics": []}
        missing = await client.post("/internal/reindex", json={"all": True})
        wrong = await client.post("/internal/reindex", json={"all": True}, headers={"X-Agent-Key": "nope"})
        assert missing.status_code == wrong.status_code == 401
        assert missing.json() == wrong.json() == {"message": "未授权"}
        other = await client.post(
            "/api/agent/chat",
            json={"conversation_id": 1, "message": "推荐"},
            cookies={"token": "alpha"},
        )
        assert other.status_code == 404
        owned = await repo.create_conversation(2)
        foreign = await client.post(
            "/api/agent/chat",
            json={"conversation_id": owned, "message": "推荐二叉树"},
            cookies={"token": "alpha"},
        )
        assert foreign.status_code == 404
        assert foreign.json() == other.json()
        async with client.stream(
            "POST",
            "/api/agent/chat",
            json={"conversation_id": None, "message": "推荐二叉树"},
            cookies={"token": "alpha"},
        ) as response:
            assert response.status_code == 200
            assert response.headers["x-accel-buffering"] == "no"
            text = ""
            async for line in response.aiter_lines():
                text += line + "\n"
        assert "event: meta" in text
        assert "event: delta" in text
        assert "event: done" in text
        assert "explanation" not in text.split("event: done")[-1]
        assert SENTINEL not in text
        first = await client.post("/api/agent/chat", json={"message": "推荐二叉树"}, cookies={"token": "alpha"})
        second = await client.post("/api/agent/chat", json={"message": "推荐二叉树"}, cookies={"token": "alpha"})
        assert first.status_code == 429 or second.status_code == 429
        busy = second if second.status_code == 429 else first
        assert busy.json()["message"] == "提问太频繁，请稍后再试"
        cleared = await client.delete("/api/agent/prefs", cookies={"token": "alpha"})
        assert cleared.json()["skip_solved"] is False
        accepted = await client.post(
            "/internal/delete",
            json={"question_ids": [12]},
            headers={"X-Agent-Key": "test-key"},
        )
        assert accepted.status_code == 200
        while app.state.tasks:
            await asyncio.gather(*list(app.state.tasks))
        assert 12 not in repo.profiles
        assert 12 not in vectors.rows


@pytest.mark.asyncio
async def test_conversation_history_stays_searchable():
    cfg, repo, vectors, chat, _, _, _, _, app = bundle(rate_limit_per_minute=100)
    add_ready(repo, vectors, question(12, 11, "层序"), "题型：二叉树。可用方法：BFS 层序遍历。", "二叉树 BFS")
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        denied = await client.get("/api/agent/conversations")
        assert denied.status_code == 401
        blank = await repo.create_conversation(1)

        async def ask(text):
            async with client.stream(
                "POST",
                "/api/agent/chat",
                json={"conversation_id": None, "message": text},
                cookies={"token": "alpha"},
            ) as response:
                assert response.status_code == 200
                body = ""
                async for line in response.aiter_lines():
                    body += line + "\n"
            assert "event: done" in body

        await ask("推荐几道二叉树的题")
        await ask("推荐动态规划")
        listed = await client.get("/api/agent/conversations", cookies={"token": "alpha"})
        assert listed.status_code == 200
        items = listed.json()["conversations"]
        assert [item["title"] for item in items] == ["推荐动态规划", "推荐几道二叉树的题"]
        assert blank not in [item["id"] for item in items]
        assert all(item["id"] != blank for item in items)
        found = await client.get("/api/agent/conversations", params={"q": "二叉树"}, cookies={"token": "alpha"})
        assert [item["title"] for item in found.json()["conversations"]] == ["推荐几道二叉树的题"]
        missed = await client.get("/api/agent/conversations", params={"q": "不存在的句子"}, cookies={"token": "alpha"})
        assert missed.json()["conversations"] == []
        long_query = await client.get("/api/agent/conversations", params={"q": "树" * 101}, cookies={"token": "alpha"})
        assert long_query.status_code == 400
        boundary = await client.get("/api/agent/conversations", params={"q": "树" * 100}, cookies={"token": "alpha"})
        assert boundary.status_code == 200
        other = await client.get("/api/agent/conversations", cookies={"token": "beta"})
        assert other.json()["conversations"] == []
        conv_id = found.json()["conversations"][0]["id"]
        for message in repo.messages[conv_id]:
            if message["role"] == "assistant":
                message["content_for_model"] = "MODEL_ONLY_" + SENTINEL
        detail = await client.get(f"/api/agent/conversations/{conv_id}", cookies={"token": "alpha"})
        assert detail.status_code == 200
        payload = detail.json()
        dumped = json.dumps(payload, ensure_ascii=False)
        assert payload["turns"][0]["user"] == "推荐几道二叉树的题"
        assert payload["turns"][0]["problems"][0]["id"] == 12
        assert payload["turns"][0]["problems"][0]["display_index"] == 11
        assert payload["turns"][0]["problems"][0]["href"] == "#/problems/12"
        assert "content_for_model" not in dumped
        assert "MODEL_ONLY_" not in dumped
        assert SENTINEL not in dumped
        assert "question_ids" not in dumped
        secret = await client.get("/api/agent/conversations", params={"q": "MODEL_ONLY_"}, cookies={"token": "alpha"})
        assert secret.json()["conversations"] == []
        repo.questions[12].is_visible = 0
        hidden_cards = await client.get(f"/api/agent/conversations/{conv_id}", cookies={"token": "alpha"})
        assert hidden_cards.json()["turns"][0]["reply"]
        assert hidden_cards.json()["turns"][0]["problems"] == []
        del repo.questions[12]
        deleted_cards = await client.get(f"/api/agent/conversations/{conv_id}", cookies={"token": "alpha"})
        assert deleted_cards.json()["turns"][0]["reply"]
        assert deleted_cards.json()["turns"][0]["problems"] == []
        foreign = await client.get(f"/api/agent/conversations/{conv_id}", cookies={"token": "beta"})
        assert foreign.status_code == 404
        missing = await client.get("/api/agent/conversations/999999", cookies={"token": "alpha"})
        assert missing.status_code == 404
        assert missing.json() == foreign.json()


@pytest.mark.asyncio
async def test_history_list_keeps_latest_fifty_of_current_user():
    _, repo, _, _, _, _, _, _, app = bundle()
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        for index in range(55):
            conv = await repo.create_conversation(1)
            await repo.commit_turn(
                conversation_id=conv,
                user_id=1,
                user_text=f"用户句子{index:02d}",
                content_public=f"公开{index:02d}",
                content_for_model=f"模型内部{index:02d}",
                question_ids=[],
                display_indexes=[],
                difficulty="",
                skip_solved=False,
                locked_question_id=None,
                intent="chitchat",
                candidate_ids=[],
                filters={},
            )
        other = await repo.create_conversation(2)
        await repo.commit_turn(
            conversation_id=other,
            user_id=2,
            user_text="别人的秘密句子",
            content_public="别人的秘密句子",
            content_for_model="别人的模型文本",
            question_ids=[],
            display_indexes=[],
            difficulty="",
            skip_solved=False,
            locked_question_id=None,
            intent="chitchat",
            candidate_ids=[],
            filters={},
        )
        listed = await client.get("/api/agent/conversations", cookies={"token": "alpha"})
        titles = [item["title"] for item in listed.json()["conversations"]]
        assert titles[0] == "用户句子54"
        assert titles[-1] == "用户句子05"
        assert len(titles) == 50
        assert "别人的秘密句子" not in titles
        matched = await client.get("/api/agent/conversations", params={"q": "用户句子"}, cookies={"token": "alpha"})
        matched_titles = [item["title"] for item in matched.json()["conversations"]]
        assert matched_titles == titles
        old = await client.get("/api/agent/conversations", params={"q": "用户句子00"}, cookies={"token": "alpha"})
        assert [item["title"] for item in old.json()["conversations"]] == ["用户句子00"]
        by_public = await client.get("/api/agent/conversations", params={"q": "公开54"}, cookies={"token": "alpha"})
        assert [item["title"] for item in by_public.json()["conversations"]] == ["用户句子54"]
        by_model = await client.get("/api/agent/conversations", params={"q": "模型内部"}, cookies={"token": "alpha"})
        assert by_model.json()["conversations"] == []
        foreign = await client.get("/api/agent/conversations", params={"q": "别人的秘密句子"}, cookies={"token": "alpha"})
        assert foreign.json()["conversations"] == []
        beta = await client.get("/api/agent/conversations", cookies={"token": "beta"})
        assert [item["title"] for item in beta.json()["conversations"]] == ["别人的秘密句子"]
        dumped = json.dumps(beta.json(), ensure_ascii=False)
        assert "别人的模型文本" not in dumped
        assert "content_for_model" not in dumped


@pytest.mark.asyncio
async def test_concurrency_limits():
    cfg, repo, vectors, chat, _, _, engine, indexer, app = bundle(max_inflight=20, queue_wait_seconds=0.3, rate_limit_per_minute=100)
    add_ready(repo, vectors, question(1, 1, "整数求和"), "加法", "整数")
    entered = 0
    hold = asyncio.Event()

    async def blocking(messages):
        nonlocal entered
        entered += 1
        yield '@@IDS {"question_ids":[],"reasons":{}}\n\n'
        yield "ok"
        await hold.wait()

    chat.stream_fn = blocking
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        tasks = []

        async def occupy(conv):
            async with client.stream(
                "POST",
                "/api/agent/chat",
                json={"conversation_id": conv, "message": "推荐几道题"},
                cookies={"token": "alpha"},
            ) as response:
                assert response.status_code == 200
                async for line in response.aiter_lines():
                    if "ok" in line:
                        await hold.wait()
                        break

        conv_ids = [await repo.create_conversation(1) for _ in range(20)]
        for conv in conv_ids:
            tasks.append(asyncio.create_task(occupy(conv)))
        for _ in range(50):
            if entered >= 20:
                break
            await asyncio.sleep(0.05)
        assert entered >= 20
        extra = await client.post(
            "/api/agent/chat",
            json={"conversation_id": None, "message": "推荐几道题"},
            cookies={"token": "alpha"},
        )
        assert extra.status_code == 429
        assert extra.json() == {"message": "助手忙，请稍后再试"}
        same = await client.post(
            "/api/agent/chat",
            json={"conversation_id": conv_ids[0], "message": "推荐几道题"},
            cookies={"token": "alpha"},
        )
        assert same.status_code == 429
        assert same.json() == {"message": "上一轮还在回答"}
        hold.set()
        await asyncio.gather(*tasks)


def test_langchain_clients_disable_thinking_and_set_dimensions():
    from app.clients import QwenReranker, build_langchain_chat

    cfg = settings()
    model = build_langchain_chat(cfg)
    extra = getattr(model, "extra_body", None) or getattr(model, "model_kwargs", {}).get("extra_body")
    assert extra["thinking"]["type"] == "disabled"
    assert model.max_retries == 0

    async def check():
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode())
            if request.url.path.endswith("/embeddings"):
                assert body["input"] == "二叉树"
                assert body["dimensions"] == 1024
                assert not str(body["input"]).startswith("query:")
                return httpx.Response(200, json={"data": [{"embedding": [0.1] * 1024}]})
            assert request.url.path.endswith("text-rerank")
            assert body["input"]["documents"] == ["甲", "乙"]
            assert "chat/completions" not in str(request.url)
            return httpx.Response(200, json={"output": {"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]}})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            from app.clients import EmbeddingClient, QwenEmbeddings

            embedder = EmbeddingClient(QwenEmbeddings(cfg, client=http))
            # base url is empty in default settings; set it
            embedder.embeddings.base_url = "http://embed.test/v1"
            vector = await embedder.embed("二叉树")
            assert len(vector) == 1024
            reranker = QwenReranker(cfg, client=http)
            reranker.url = "http://embed.test/api/v1/services/rerank/text-rerank/text-rerank"
            scores = await reranker.rerank("二叉树", ["甲", "乙"])
            assert scores[1] > scores[0]

    asyncio.run(check())


@pytest.mark.asyncio
async def test_follow_up_keeps_filters_and_excludes_shown(world):
    cfg, repo, vectors, chat, embed, rerank, engine, _, _ = world
    cfg.rerank_top_n = 1
    for i in range(1, 4):
        add_ready(repo, vectors, question(i, i, "二叉树"), "BFS 层序遍历", "二叉树")
    repo.submissions.append((1, 3, "AC"))
    conv, first = await run_turn(engine, repo, 1, "推荐二叉树", difficulty_set=True,
                                 difficulty_value="中等", skip_set=True, skip_value=True)
    _, second = await run_turn(engine, repo, 1, "换一批", conv)
    assert {done_of(turn)["problems"][0]["id"] for turn in (first, second)} == {1, 2}
    assert repo.checkpoints[conv]["filters"] == {"difficulty": "中等", "skip_solved": True}
    assert "二叉树" in embed.calls[-1] == rerank.queries[-1]


@pytest.mark.asyncio
async def test_focus_survives_smalltalk_and_progress(world):
    _, repo, vectors, chat, _, _, engine, _, _ = world
    add_ready(repo, vectors, question(1, 11, "遍历"), "BFS 层序遍历", "二叉树")
    repo.questions[2] = question(2, 12, "隐藏", visible=0)
    repo.submissions.extend([(1, 1, "WA"), (1, 1, "AC"), (1, 2, "AC"), (2, 1, "AC")])
    conv, _ = await run_turn(engine, repo, 1, "讲讲 #11", None)
    await run_turn(engine, repo, 1, "谢谢", conv)
    assert any(m["content"] == "讲讲 #11" for m in chat.complete_calls[-1])
    _, progress = await run_turn(engine, repo, 1, "我的刷题进度", conv)
    assert "提交过 1 道，通过 1 道" in done_of(progress)["reply"]
    _, again = await run_turn(engine, repo, 1, "继续讲", conv)
    assert done_of(again)["problems"][0]["id"] == 1
    _, other = await run_turn(engine, repo, 2, "我的刷题进度")
    assert "通过 1 道" in done_of(other)["reply"]


@pytest.mark.asyncio
async def test_keyword_only_when_models_down(world):
    _, repo, vectors, _, embedder, rerank, engine, _, _ = world
    add_ready(repo, vectors, question(1, 1, "二叉树"), "BFS 层序遍历", "二叉树")

    async def offline(*args):
        raise TimeoutError

    embedder.embed = rerank.rerank = offline
    _, events = await run_turn(engine, repo, 1, "推荐二叉树")
    assert done_of(events)["problems"][0]["id"] == 1


def test_mysql_reuse_and_error_returns_slot():
    from app.stores import MysqlStore

    class Conn:
        open = True

        def ping(self, reconnect):
            if not self.open:
                raise OSError

        def close(self):
            self.open = False

    db = MysqlStore(settings(db_workers=1), None)
    db._connect = Conn
    with db._borrow() as first:
        pass
    with db._borrow() as second:
        assert first is second
        second.close()
    with pytest.raises(ValueError):
        with db._borrow() as third:
            assert third is not first
            raise ValueError
    with db._borrow() as fourth:
        assert fourth.open and not third.open


@pytest.mark.asyncio
async def test_catalog_without_vectors_and_missing_model_ids(world):
    _, repo, vectors, chat, embed, _, engine, _, _ = world
    add_ready(repo, vectors, question(9, 0, "整数求和", "简单"), "加法", "整数")
    repo.profiles[9].milvus_synced = False

    async def offline(*args):
        raise TimeoutError

    async def no_ids(messages):
        yield '@@IDS {"question_ids":[]}\n\n这道题考查加法。'

    embed.embed = offline
    conv, first = await run_turn(engine, repo, 1, "推荐几道入门题")
    assert done_of(first)["problems"][0]["id"] == 9
    chat.stream_fn = no_ids
    for query in ("讲讲第一道怎么做", "继续讲"):
        _, events = await run_turn(engine, repo, 1, query, conv)
        assert done_of(events)["problems"][0]["id"] == 9
    assert await repo.last_locked_id(conv) == 9


@pytest.mark.asyncio
async def test_prefs_across_conversations(world):
    _, repo, _, _, _, _, engine, _, _ = world
    await run_turn(engine, repo, 1, "我最近在练二叉树，以后都跳过我做过的")
    _, events = await run_turn(engine, repo, 1, "我的偏好")
    assert "二叉树" in done_of(events)["reply"]
    _, events = await run_turn(engine, repo, 2, "我的偏好")
    assert "二叉树" not in done_of(events)["reply"]


@pytest.mark.asyncio
async def test_algorithm_followup_and_rewritten_query(world):
    _, repo, _, chat, embedder, _, engine, _, _ = world

    async def decide(messages):
        if "推荐" in messages[-1]["content"]:
            return '{"intent":"recommend","query":"二分查找"}'
        return '{"intent":"algorithm"}'

    async def answer(messages):
        yield "每轮缩小一半，"
        yield "复杂度为 O(log n)。"

    chat.complete = decide
    chat.stream_fn = answer
    conv, first = await run_turn(engine, repo, 1, "二分查找是什么")
    assert done_of(first)["problems"] == []
    _, follow = await run_turn(engine, repo, 1, "为什么", conv)
    assert done_of(follow)["intent"] == "algorithm"
    assert chat.stream_calls[-1][-2]["content"] == done_of(first)["reply"]
    assert not embedder.calls
    await run_turn(engine, repo, 1, "推荐这种简单题，跳过已 AC", conv)
    assert parse_message("跳过已 AC").skip is True
    assert embedder.calls == ["二分查找"]
    last = (await repo.recent_rounds(conv, 1))[-1]
    assert last.user_text == "推荐这种简单题，跳过已 AC" and last.difficulty == "简单"


@pytest.mark.asyncio
async def test_first_delta_before_model_finishes(world):
    import asyncio
    _, repo, vectors, chat, _, _, engine, _, _ = world
    add_ready(repo, vectors, question(1, 0, "二叉树"), "BFS 层序遍历", "二叉树")
    resume = asyncio.Event()

    async def delayed(messages):
        yield '@@IDS {"question_ids":[1]}\n先'
        await resume.wait()
        yield "看根节点"

    chat.stream_fn = delayed
    conv = await repo.create_conversation(1)
    events = engine.events(user_id=1, conversation_id=conv, message="推荐二叉树",
                           difficulty_set=False, difficulty_value="", skip_set=False, skip_value=False)
    assert (await anext(events))[0] == "meta"
    kind, data = await asyncio.wait_for(anext(events), 3)
    assert kind == "delta" and data["text"] == "先"
    resume.set()
    rest = [item async for item in events]
    assert done_of(rest)["reply"] == "先看根节点"


@pytest.mark.asyncio
async def test_chat_memory_and_titles(world):
    _, repo, _, chat, embedder, _, engine, _, _ = world

    async def answer(messages):
        yield "今天怎么样？"

    chat.stream_fn = answer
    await run_turn(engine, repo, 1, "记住：叫我小雨")
    assert await repo.get_personal_prefs(2) == {}
    conv, first = await run_turn(engine, repo, 1, "你好")
    assert "小雨" in str(chat.stream_calls[-1])
    _, follow = await run_turn(engine, repo, 1, "然后呢", conv)
    assert chat.stream_calls[-1][-2]["content"] == done_of(first)["reply"]
    await run_turn(engine, repo, 1, "清空长期记忆")
    assert not await repo.get_personal_prefs(1)
    repo.questions[501] = question(501, 101, "雨天")
    repo.questions[502] = question(502, 102, "雨夜", visible=0)
    _, found = await run_turn(engine, repo, 1, "查题名：雨")
    assert done_of(found)["reply"] == "第101题 雨天"
    assert not embedder.calls


@pytest.mark.asyncio
async def test_mysql_title_projection(world):
    from unittest.mock import MagicMock
    from app.stores import MysqlStore

    store = MysqlStore(world[0], None)
    store._borrow = MagicMock()
    cursor = store._borrow.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [(12, "100%")]
    assert await store.search_titles("%") == [(12, "100%")]
    sql, params = cursor.execute.call_args.args
    assert params == ("%",)
    assert "is_visible=1" in sql and "LIMIT 10" in sql


@pytest.mark.asyncio
async def test_natural_preferences_and_tools(world):
    _, repo, _, chat, _, _, engine, _, _ = world
    repo.questions[501] = question(501, 101, "二分答案")
    repo.submissions.append((1, 501, "AC"))
    repo.personal_prefs[1] = {"legacy": "准备校赛"}
    choices = iter([
        {"intent": "algorithm", "profile": {"nickname": "小沐", "programming_language": "C++"}},
        {"intent": "chitchat", "profile": {"nickname": "阿沐", "reply_language": "中文"},
         "practice": {"default_difficulty": "中等"}},
        {"intent": "algorithm", "profile": {}},
        {"intent": "memory_read"},
        {"intent": "search_titles", "query": "二分"},
        {"intent": "progress"},
        {"intent": "memory_clear"}, {"clear": False},
        {"intent": "memory_clear"}, {"clear": True},
    ])

    async def decide(messages):
        return json.dumps(next(choices))

    chat.complete = decide
    await run_turn(engine, repo, 1, "我叫小沐，平时用C++，能讲下二分吗？")
    assert "小沐" in str(chat.stream_calls[-1]) and "C++" in str(chat.stream_calls[-1])
    await run_turn(engine, repo, 1, "还是喊我阿沐吧，习惯中文，今后练中等难度")
    await run_turn(engine, repo, 1, "这次用Java说说DFS")
    assert "C++" in str(chat.stream_calls[-1])
    _, read = await run_turn(engine, repo, 1, "对我还有哪些印象？")
    reply = done_of(read)["reply"]
    assert all(x in reply for x in ("阿沐", "中文", "C++", "准备校赛"))
    assert "Java" not in reply and "小沐" not in reply
    _, titles = await run_turn(engine, repo, 1, "有没有标题包含二分的？")
    assert "二分答案" in done_of(titles)["reply"]
    _, progress = await run_turn(engine, repo, 1, "我一共拿下几道了？")
    assert "通过 1 道" in done_of(progress)["reply"]
    await run_turn(engine, repo, 1, "不要清空我的记忆")
    assert (await repo.get_personal_prefs(1))["nickname"] == "阿沐"
    await run_turn(engine, repo, 1, "把关于我的记忆全忘了吧")
    assert not await repo.get_personal_prefs(1)
    assert (await repo.get_prefs(1)).default_difficulty == "中等"


@pytest.mark.asyncio
async def test_invalid_proposals_and_failed_generation_do_not_write(world):
    _, repo, _, chat, _, _, engine, _, _ = world

    async def invalid(messages):
        return json.dumps({"intent": "chitchat", "user_id": 2,
                           "profile": {"nickname": "凭空猜的", "password": "abc", "style": ["abc"]},
                           "practice": {"skip_solved": "false", "focus_topics": ["臆测"], "default_difficulty": 1}})

    chat.complete = invalid
    await run_turn(engine, repo, 1, "abc")
    assert not repo.prefs and not repo.personal_prefs

    async def valid(messages):
        return '{"intent":"chitchat","profile":{"nickname":"小林"}}'

    async def broken(messages):
        yield "你好"
        raise RuntimeError("model offline")

    chat.complete = valid
    chat.stream_fn = broken
    _, results = await run_turn(engine, repo, 1, "我叫小林")
    assert results[-1][0] == "error" and not repo.personal_prefs


def test_model_preference_field_validation():
    from app.preferences import profile_changes, practice_changes

    message = "以后叫我小鹿，习惯用 C++，我在练二分"
    assert profile_changes({"nickname": "小鹿", "programming_language": "C++",
                            "style": "随便", "legacy": "小鹿"}, message) == {
        "nickname": "小鹿", "programming_language": "C++"}
    assert practice_changes({"focus_topics": ["二分", "二分"], "skip_solved": False},
                            message) == {"focus_topics": ["二分"], "skip_solved": False}
    assert not profile_changes({"nickname": "13800000000"}, "手机号13800000000")
    assert not practice_changes({"focus_topics": ["二分"] * 6, "skip_solved": 1}, message)
