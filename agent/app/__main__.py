from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

import uvicorn

from .clients import build_models
from .config import Settings
from .engine import Engine
from .httpapi import create_app
from .indexer import Indexer
from .limiter import Limiter, RateLimiter
from .stores import CompositeRepo, MysqlStore, PgStore
from .vectors import MilvusVectors

log = logging.getLogger("miooj.agent")


def build_production_app(settings: Settings):
    logging.basicConfig(level=logging.INFO)
    executor = ThreadPoolExecutor(max_workers=max(1, settings.db_workers), thread_name_prefix="agent-db")
    mysql = MysqlStore(settings, executor)
    postgres = PgStore(settings.pg_dsn, executor)
    try:
        if settings.pg_dsn:
            postgres.ensure_schema()
    except Exception:
        log.warning("postgres schema skipped")
    vectors = MilvusVectors(settings.milvus_uri)
    try:
        vectors.ensure_collection()
    except Exception:
        log.warning("milvus collection skipped")
    chat, embedder, reranker = build_models(settings)
    repo = CompositeRepo(mysql, postgres)
    indexer = Indexer(repo, vectors, chat, embedder)
    engine = Engine(repo, vectors, chat, embedder, reranker, settings)
    limiter = Limiter(settings.max_inflight, settings.queue_wait_seconds)
    rate = RateLimiter(settings.rate_limit_per_minute)
    return create_app(settings, repo, vectors, engine, indexer, limiter, rate)


def main() -> None:
    settings = Settings.load()
    if settings.agent_host != "127.0.0.1":
        raise SystemExit("agent listens on 127.0.0.1 only")
    if settings.embedding_dimensions != 1024:
        raise SystemExit("EMBEDDING_DIMENSIONS must be 1024")
    uvicorn.run(build_production_app(settings), host="127.0.0.1", port=settings.agent_port)


if __name__ == "__main__":
    main()
