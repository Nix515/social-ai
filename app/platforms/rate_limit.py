import asyncio
import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    updated_at: float
    lock: asyncio.Lock


class TokenBucket:
    def __init__(self, capacity: int, refill_per_second: float):
        if capacity <= 0 or refill_per_second <= 0:
            raise ValueError("Token bucket capacity and refill rate must be positive")
        self.capacity = capacity
        self.refill_per_second = refill_per_second
        self._buckets: dict[str, _Bucket] = {}

    async def acquire(self, key: str) -> None:
        bucket = self._buckets.setdefault(
            key, _Bucket(float(self.capacity), time.monotonic(), asyncio.Lock())
        )
        async with bucket.lock:
            now = time.monotonic()
            bucket.tokens = min(
                self.capacity,
                bucket.tokens + (now - bucket.updated_at) * self.refill_per_second,
            )
            bucket.updated_at = now
            if bucket.tokens < 1:
                await asyncio.sleep((1 - bucket.tokens) / self.refill_per_second)
                bucket.updated_at = time.monotonic()
                bucket.tokens = 0
            else:
                bucket.tokens -= 1
