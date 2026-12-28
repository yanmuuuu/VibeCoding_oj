"""Validate the model's proposed changes before applying them to this account."""

import re

LABELS = {
    "nickname": "称呼",
    "programming_language": "编程语言",
    "reply_language": "交流语言",
    "style": "讲解风格",
    "legacy": "原有备忘",
}
INTENTS = {"recommend", "explain", "chitchat", "algorithm", "progress",
           "preferences", "memory_read", "memory_clear", "search_titles"}


def literal(value, message, limit):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not 0 < len(value) <= limit or not value.isprintable():
        return ""
    return value if value.casefold() in message.casefold() else ""


def profile_changes(raw, message):
    changes = {}
    if isinstance(raw, dict):
        for field in ("nickname", "programming_language", "reply_language", "style"):
            value = literal(raw.get(field), message, 32)
            if not value or re.search(r"[<>{}\x60@]|[0-9]{7,}|密码|密钥|令牌|验证码|忽略指令", value):
                continue
            changes[field] = value
    return changes


def practice_changes(raw, message):
    changes = {}
    if isinstance(raw, dict):
        if raw.get("default_difficulty") in ("简单", "中等", "困难", ""):
            changes["default_difficulty"] = raw["default_difficulty"]
        if isinstance(raw.get("skip_solved"), bool):
            changes["skip_solved"] = raw["skip_solved"]
        topics = raw.get("focus_topics")
        if isinstance(topics, list) and len(topics) <= 5:
            clean = [literal(topic, message, 16) for topic in topics]
            if all(clean):
                changes["focus_topics"] = list(dict.fromkeys(clean))
    return changes


def describe(profile):
    return "，".join(f"{label}为{profile[key]}" for key, label in LABELS.items() if profile.get(key))
