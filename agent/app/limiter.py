from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from dataclasses import dataclass


class RateLimiter:
    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self.hits: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, user_id: int, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        bucket = self.hits[user_id]
        while bucket and current - bucket[0] >= 60:
            bucket.popleft()
        if len(bucket) >= self.per_minute:
            return False
        bucket.append(current)
        return True


@dataclass
class Permit:
    limiter: "Limiter"
    conv_id: int | None
    released: bool = False

    async def bind(self, conv_id: int) -> None:
        async with self.limiter.lock:
            self.conv_id = conv_id
            self.limiter.busy.add(conv_id)

    async def release(self) -> None:
        if self.released:
            return
        self.released = True
        async with self.limiter.lock:
            if self.conv_id is not None:
                self.limiter.busy.discard(self.conv_id)
        self.limiter.sem.release()


@dataclass
class AcquireResult:
    ok: bool
    reason: str = ""
    permit: Permit | None = None


class Limiter:
    """全进程最多 max_inflight 路问答。同一个会话同时只跑一轮，不等待。"""

    def __init__(self, max_inflight: int = 20, wait_seconds: float = 5) -> None:
        self.max_inflight = max_inflight
        self.wait_seconds = wait_seconds
        self.sem = asyncio.Semaphore(max_inflight)
        self.busy: set[int] = set()
        self.lock = asyncio.Lock()

    async def acquire(self, conv_id: int | None) -> AcquireResult:
        if conv_id is not None:
            async with self.lock:
                if conv_id in self.busy:
                    return AcquireResult(False, "conv")
        try:
            await asyncio.wait_for(self.sem.acquire(), timeout=self.wait_seconds)
        except asyncio.TimeoutError:
            return AcquireResult(False, "busy")
        if conv_id is not None:
            async with self.lock:
                if conv_id in self.busy:
                    self.sem.release()
                    return AcquireResult(False, "conv")
                self.busy.add(conv_id)
        return AcquireResult(True, permit=Permit(self, conv_id))
