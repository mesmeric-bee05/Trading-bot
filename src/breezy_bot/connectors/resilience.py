"""Resilience helpers: token bucket rate limiting, request circuit breaker, safe retries."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, TypeVar

T = TypeVar("T")


class TokenBucket:
    """Token-bucket rate limiter. ``rate`` tokens per second, burst ``capacity``."""

    def __init__(self, rate: float, capacity: float, clock: Callable[[], float] = time.monotonic):
        if rate <= 0 or capacity <= 0:
            raise ValueError("rate and capacity must be positive")
        self.rate = rate
        self.capacity = capacity
        self._clock = clock
        self._tokens = capacity
        self._last = clock()
        self._lock = threading.Lock()

    def try_acquire(self, tokens: float = 1.0) -> bool:
        with self._lock:
            now = self._clock()
            elapsed = max(0.0, now - self._last)
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            self._last = now
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False


@dataclass
class RequestCircuitBreaker:
    """Opens after ``failure_threshold`` errors inside ``window_s``.

    Half-open after ``recovery_s``: one trial request is allowed through.
    """

    failure_threshold: int = 5
    window_s: float = 10.0
    recovery_s: float = 30.0
    clock: Callable[[], float] = time.monotonic
    _failures: list[float] = field(default_factory=list)
    _opened_at: float | None = None
    _state: str = "closed"
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def state(self) -> str:
        return self._state

    def allow(self) -> bool:
        with self._lock:
            if self._state == "open":
                if self.clock() - (self._opened_at or 0.0) >= self.recovery_s:
                    self._state = "half_open"
                    return True
                return False
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures.clear()
            self._state = "closed"
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            now = self.clock()
            self._failures = [t for t in self._failures if now - t <= self.window_s]
            self._failures.append(now)
            if self._state == "half_open" or len(self._failures) >= self.failure_threshold:
                self._state = "open"
                self._opened_at = now


class CircuitOpenError(RuntimeError):
    pass


def retry_read(fn: Callable[[], T], attempts: int = 3, base_delay: float = 0.05,
               max_delay: float = 1.0, breaker: RequestCircuitBreaker | None = None,
               sleep: Callable[[float], None] = time.sleep) -> T:
    """Retry an idempotent read (GET/query) with exponential backoff and jitter.

    Never use this for order submission. Non-idempotent operations must rely on
    client order IDs and explicit unknown-state resolution instead.
    """
    last_exc: Exception | None = None
    for i in range(attempts):
        if breaker is not None and not breaker.allow():
            raise CircuitOpenError("circuit breaker open")
        try:
            result = fn()
            if breaker is not None:
                breaker.record_success()
            return result
        except Exception as exc:  # noqa: BLE001 - re-raised below
            last_exc = exc
            if breaker is not None:
                breaker.record_failure()
            if i == attempts - 1:
                break
            delay = min(max_delay, base_delay * (2 ** i))
            sleep(delay * (0.5 + random.random()))
    assert last_exc is not None
    raise last_exc
