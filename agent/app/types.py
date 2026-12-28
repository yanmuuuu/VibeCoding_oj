from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PublicQuestion:
    id: int
    display_index: int
    title: str
    description: str = ""
    input_format: str = ""
    output_format: str = ""
    sample_input: str = ""
    sample_output: str = ""
    difficulty: str = "简单"
    time_limit: int = 1
    memory_limit: int = 256
    is_visible: int = 1
    updated_at: str = ""


@dataclass
class Profile:
    question_id: int
    display_index: int
    title: str
    difficulty: str
    source_updated_at: str
    method_summary: str
    keywords: str
    solution_summary: str
    content_hash: str
    milvus_synced: bool


@dataclass
class MethodView:
    """推荐和重排能看见的档案。没有解法摘要。"""

    question_id: int
    display_index: int
    title: str
    difficulty: str
    method_summary: str
    keywords: str
    milvus_synced: bool


@dataclass
class SessionUser:
    user_id: int
    username: str
    is_banned: int


@dataclass
class Prefs:
    user_id: int
    default_difficulty: str = ""
    skip_solved: bool = False
    focus_topics: list[str] = field(default_factory=list)


@dataclass
class Round:
    user_text: str
    content_for_model: str
    intent: str = ""
    difficulty: str = ""
    skip_solved: bool = False
    question_ids: tuple[int, ...] = ()
