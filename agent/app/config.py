from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _parse_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    return float(raw)


@dataclass
class Settings:
    agent_host: str = "127.0.0.1"
    agent_port: int = 8090
    agent_internal_key: str = ""
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = ""
    mysql_password: str = ""
    mysql_database: str = "vibeoj"
    pg_dsn: str = ""
    milvus_uri: str = "http://127.0.0.1:19530"
    chat_base_url: str = "https://api.deepseek.com"
    chat_model: str = "deepseek-flash"
    chat_api_key: str = ""
    embedding_base_url: str = ""
    embedding_model: str = "text-embedding-v4"
    embedding_dimensions: int = 1024
    embedding_api_key: str = ""
    rerank_url: str = ""
    rerank_model: str = "qwen3.7-text-rerank"
    rerank_api_key: str = ""
    recall_limit: int = 20
    rerank_top_n: int = 5
    max_inflight: int = 20
    queue_wait_seconds: float = 5
    rate_limit_per_minute: int = 30
    max_message_chars: int = 4000
    history_rounds: int = 8
    chat_timeout: float = 60
    embed_timeout: float = 20
    rerank_timeout: float = 20
    db_workers: int = 20

    @classmethod
    def load(cls, env_file: str | None = None) -> "Settings":
        path = Path(env_file) if env_file else Path(__file__).resolve().parents[1] / ".env"
        _parse_env_file(path)
        workers = _env_int("DB_WORKERS", 20)
        inflight = _env_int("MAX_INFLIGHT", 20)
        return cls(
            agent_host=_env("AGENT_HOST", "127.0.0.1") or "127.0.0.1",
            agent_port=_env_int("AGENT_PORT", 8090),
            agent_internal_key=_env("AGENT_INTERNAL_KEY"),
            mysql_host=_env("MYSQL_HOST", "127.0.0.1"),
            mysql_port=_env_int("MYSQL_PORT", 3306),
            mysql_user=_env("MYSQL_USER"),
            mysql_password=_env("MYSQL_PASSWORD"),
            mysql_database=_env("MYSQL_DATABASE", "vibeoj"),
            pg_dsn=_env("PG_DSN"),
            milvus_uri=_env("MILVUS_URI", "http://127.0.0.1:19530"),
            chat_base_url=_env("CHAT_BASE_URL", "https://api.deepseek.com"),
            chat_model=_env("CHAT_MODEL", "deepseek-flash"),
            chat_api_key=_env("CHAT_API_KEY"),
            embedding_base_url=_env("EMBEDDING_BASE_URL"),
            embedding_model=_env("EMBEDDING_MODEL", "text-embedding-v4"),
            embedding_dimensions=_env_int("EMBEDDING_DIMENSIONS", 1024),
            embedding_api_key=_env("EMBEDDING_API_KEY"),
            rerank_url=_env("RERANK_URL"),
            rerank_model=_env("RERANK_MODEL", "qwen3.7-text-rerank"),
            rerank_api_key=_env("RERANK_API_KEY"),
            recall_limit=_env_int("RECALL_LIMIT", 20),
            rerank_top_n=_env_int("RERANK_TOP_N", 5),
            max_inflight=inflight,
            queue_wait_seconds=_env_float("QUEUE_WAIT_SECONDS", 5),
            rate_limit_per_minute=_env_int("RATE_LIMIT_PER_MINUTE", 30),
            max_message_chars=_env_int("MAX_MESSAGE_CHARS", 4000),
            history_rounds=_env_int("HISTORY_ROUNDS", 8),
            chat_timeout=_env_float("CHAT_TIMEOUT", 60),
            embed_timeout=_env_float("EMBED_TIMEOUT", 20),
            rerank_timeout=_env_float("RERANK_TIMEOUT", 20),
            db_workers=min(workers, inflight),
        )
