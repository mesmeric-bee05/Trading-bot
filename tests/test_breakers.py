"""Circuit breakers: trip, cooldown, manual re-arm with role checks."""

import pytest

from breezy_bot.risk.breakers import BreakerBank, BreakerSpec, CircuitBreaker, default_breakers


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_trips_at_threshold_within_window():
    clock = Clock()
    cb = CircuitBreaker(BreakerSpec("rejects", threshold=3, window_s=10), clock=clock)
    assert not cb.is_tripped()
    cb.record_event(); cb.record_event()
    assert not cb.is_tripped()
    cb.record_event()
    assert cb.is_tripped()
    assert cb.state().trips == 1


def test_events_outside_window_expire():
    clock = Clock()
    cb = CircuitBreaker(BreakerSpec("rejects", threshold=3, window_s=10), clock=clock)
    cb.record_event(); clock.t = 5; cb.record_event()
    clock.t = 20  # first two events are outside the 10s window
    cb.record_event()
    assert not cb.is_tripped()


def test_manual_breaker_requires_authorized_rearm():
    clock = Clock()
    cb = CircuitBreaker(BreakerSpec("manual", threshold=1, rearm="manual"), clock=clock)
    cb.record_event()
    assert cb.is_tripped()
    clock.t = 10_000
    assert cb.is_tripped()  # manual breaker does not auto-release
    with pytest.raises(PermissionError):
        cb.rearm("viewer")
    assert cb.rearm("admin")
    assert not cb.is_tripped()


def test_auto_breaker_releases_after_cooldown():
    clock = Clock()
    cb = CircuitBreaker(
        BreakerSpec("stale", threshold=1, rearm="auto", cooldown_s=30), clock=clock
    )
    cb.record_event()
    assert cb.is_tripped()
    clock.t = 31
    assert not cb.is_tripped()


def test_breaker_bank():
    clock = Clock()
    bank = BreakerBank([BreakerSpec("a", threshold=2, window_s=5)], clock=clock)
    bank.record("a"); bank.record("a")
    assert bank.is_tripped("a") and bank.any_tripped() == ["a"]
    bank.rearm("a", "admin")
    assert not bank.is_tripped("a")


def test_default_breakers_defined():
    names = {s.name for s in default_breakers()}
    assert {"reject_storm", "auth_failure", "stale_data"} <= names
