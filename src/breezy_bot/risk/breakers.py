"""Stateful circuit breakers: trip, cooldown, and manual re-arm by role."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass
class BreakerSpec:
    name: str
    threshold: int = 5               # events in window to trip
    window_s: float = 60.0
    cooldown_s: float = 300.0
    action: str = "halt_trading"     # halt_trading | flatten | pause_strategy
    rearm: str = "manual"            # manual | auto
    rearm_roles: tuple[str, ...] = ("admin", "trader")


@dataclass
class BreakerState:
    name: str
    tripped: bool
    tripped_at: Optional[float]
    rearmed_at: Optional[float]
    trips: int
    events: list[float] = field(default_factory=list)


class CircuitBreaker:
    """Counts events in a rolling window. Trips when count reaches threshold."""

    def __init__(self, spec: BreakerSpec, clock: Callable[[], float] = time.monotonic):
        self.spec = spec
        self._clock = clock
        self._tripped = False
        self._tripped_at: Optional[float] = None
        self._rearmed_at: Optional[float] = None
        self._trips = 0
        self._events: list[float] = []

    def record_event(self) -> bool:
        now = self._clock()
        self._events = [t for t in self._events if now - t <= self.spec.window_s]
        self._events.append(now)
        if not self._tripped and len(self._events) >= self.spec.threshold:
            self._tripped = True
            self._tripped_at = now
            self._trips += 1
        return self._tripped

    def trip(self) -> None:
        if not self._tripped:
            self._tripped = True
            self._tripped_at = self._clock()
            self._trips += 1

    def is_tripped(self) -> bool:
        """True while tripped. Auto breakers release after the cooldown."""
        if not self._tripped:
            return False
        if self.spec.rearm == "auto" and self._tripped_at is not None:
            if self._clock() - self._tripped_at >= self.spec.cooldown_s:
                self._tripped = False
                self._tripped_at = None
                self._rearmed_at = self._clock()
                self._events.clear()
                return False
        return True

    def rearm(self, role: str, now: Optional[float] = None) -> bool:
        if not self._tripped:
            return True
        if role not in self.spec.rearm_roles:
            raise PermissionError(f"role {role!r} cannot re-arm breaker {self.spec.name!r}")
        self._tripped = False
        self._tripped_at = None
        self._rearmed_at = self._clock() if now is None else now
        self._events.clear()
        return True

    def state(self) -> BreakerState:
        return BreakerState(
            name=self.spec.name, tripped=self.is_tripped(), tripped_at=self._tripped_at,
            rearmed_at=self._rearmed_at, trips=self._trips, events=list(self._events),
        )


class BreakerBank:
    """Named set of breakers for one account/engine."""

    def __init__(self, specs: list[BreakerSpec], clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._breakers = {s.name: CircuitBreaker(s, clock=clock) for s in specs}

    def record(self, name: str, count: int = 1) -> None:
        breaker = self._breakers.get(name)
        if breaker is None:
            return
        for _ in range(count):
            breaker.trip() if breaker.record_event() else None

    def trip(self, name: str) -> None:
        if name in self._breakers:
            self._breakers[name].trip()

    def is_tripped(self, name: str) -> bool:
        b = self._breakers.get(name)
        return bool(b and b.is_tripped())

    def any_tripped(self) -> list[str]:
        return [n for n, b in self._breakers.items() if b.is_tripped()]

    def rearm(self, name: str, role: str) -> bool:
        if name not in self._breakers:
            raise KeyError(name)
        return self._breakers[name].rearm(role)

    def state(self) -> list[BreakerState]:
        return [b.state() for b in self._breakers.values()]


def default_breakers() -> list[BreakerSpec]:
    return [
        BreakerSpec("reject_storm", threshold=5, window_s=60.0, cooldown_s=120.0,
                    action="pause_strategy"),
        BreakerSpec("order_error_storm", threshold=5, window_s=60.0, cooldown_s=120.0),
        BreakerSpec("auth_failure", threshold=3, window_s=300.0, cooldown_s=900.0,
                    action="halt_trading"),
        BreakerSpec("stale_data", threshold=1, window_s=1.0, cooldown_s=60.0,
                    action="halt_trading", rearm="auto"),
    ]
