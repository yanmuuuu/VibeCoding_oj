from __future__ import annotations

import json
import re

from .constants import CODE_FENCE_REPLACEMENT


class ProtocolParser:
    """把模型输出里的题号行和讲解字段从用户可见正文里拆开。"""

    def __init__(self) -> None:
        self.phase = "ids"
        self.buf = ""
        self.field = "reply"
        self.question_ids: list[int] = []
        self.reasons: dict[int, str] = {}

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        self.buf += chunk
        out: list[tuple[str, str]] = []
        if self.phase == "ids":
            # Some providers put the JSON on the next line, even across chunks.
            self.buf = self.buf.lstrip()
            if self.buf.startswith("@@IDS"):
                payload = self.buf[5:].lstrip()
                if not payload:
                    return []
                self.buf = "@@IDS " + payload
            if "\n" not in self.buf:
                return []
            line, rest = self.buf.split("\n", 1)
            self.buf = rest[1:] if rest.startswith("\n") else rest
            self.phase = "body"
            parsed = _parse_ids_line(line.strip())
            if parsed is None and not line.startswith("@@IDS"):
                out.append(("reply", line + "\n"))
            elif parsed is not None:
                self.question_ids = parsed[0]
                self.reasons = parsed[1]
        out.extend(self._drain(final=False))
        return out

    def finish(self) -> list[tuple[str, str]]:
        if self.phase == "ids":
            line = self.buf
            self.buf = ""
            self.phase = "body"
            parsed = _parse_ids_line(line.strip())
            if parsed is None:
                return [("reply", line)] if line and not line.startswith("@@IDS") else []
            self.question_ids = parsed[0]
            self.reasons = parsed[1]
            return []
        return self._drain(final=True)

    def _drain(self, final: bool) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        while True:
            idx = self.buf.find("@@FIELD")
            if idx == -1:
                if not final:
                    # Only a partial marker can continue in the next model chunk.
                    hold = next((n for n in range(6, 0, -1)
                                 if self.buf.endswith("@@FIELD"[:n])), 0)
                    end = len(self.buf) - hold
                    if end:
                        out.append((self.field, self.buf[:end]))
                        self.buf = self.buf[end:]
                elif self.buf:
                    out.append((self.field, self.buf))
                    self.buf = ""
                break
            before = self.buf[:idx]
            if before:
                out.append((self.field, before))
            rest = self.buf[idx:]
            newline = rest.find("\n")
            if newline == -1:
                self.buf = rest
                if final:
                    out.append((self.field, rest))
                    self.buf = ""
                break
            marker = rest[:newline].strip()
            self.buf = rest[newline + 1 :]
            if marker == "@@FIELD explanation":
                self.field = "explanation"
            elif marker == "@@FIELD reply":
                self.field = "reply"
        return out


def _parse_ids_line(line: str) -> tuple[list[int], dict[int, str]] | None:
    if not line.startswith("@@IDS"):
        return None
    raw = line[len("@@IDS") :].strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    ids = []
    for item in data.get("question_ids") or []:
        if isinstance(item, bool) or not isinstance(item, int):
            continue
        ids.append(item)
    reasons = {}
    raw_reasons = data.get("reasons") or {}
    if isinstance(raw_reasons, dict):
        for key, value in raw_reasons.items():
            try:
                reasons[int(key)] = str(value)
            except (TypeError, ValueError):
                continue
    return ids, reasons


_MAIN = re.compile(r"(?<![A-Za-z0-9_])main(?![A-Za-z0-9_])")


class FenceFilter:
    def __init__(self) -> None:
        self.buf = ""
        self.in_fence = False

    def feed(self, text: str) -> list[str]:
        self.buf += text
        out: list[str] = []
        while True:
            if not self.in_fence:
                start = self.buf.find("```")
                if start == -1:
                    end = len(self.buf.rstrip("`"))
                    if end:
                        out.append(self.buf[:end])
                        self.buf = self.buf[end:]
                    break
                if start:
                    out.append(self.buf[:start])
                self.buf = self.buf[start:]
                self.in_fence = True
                continue
            close = self.buf.find("```", 3)
            if close == -1:
                break
            block = self.buf[: close + 3]
            self.buf = self.buf[close + 3 :]
            self.in_fence = False
            out.append(_render_fence(block))
        return [piece for piece in out if piece]

    def finish(self) -> list[str]:
        if not self.buf:
            return []
        if self.in_fence:
            text = _render_fence(self.buf) if self.buf.startswith("```") else self.buf
        else:
            text = self.buf
        self.buf = ""
        self.in_fence = False
        return [text] if text else []


def _render_fence(block: str) -> str:
    inner = block[3:-3] if block.startswith("```") and block.endswith("```") and len(block) >= 6 else block[3:]
    if "#include" in inner or _MAIN.search(inner):
        return CODE_FENCE_REPLACEMENT
    if block.startswith("```") and block.endswith("```") and len(block) >= 6:
        return block
    return block
