from __future__ import annotations

import hashlib

from .types import PublicQuestion

HASH_FIELDS = (
    "title",
    "description",
    "input_format",
    "output_format",
    "sample_input",
    "sample_output",
    "difficulty",
)
FIELD_SEPARATOR = "\x1e"


def content_hash(question: PublicQuestion) -> str:
    parts = [str(getattr(question, name) or "") for name in HASH_FIELDS]
    blob = FIELD_SEPARATOR.join(parts).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
