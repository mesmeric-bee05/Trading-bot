"""Observability: Prometheus text metrics, structured JSON logs with secret redaction."""

from __future__ import annotations

import json
import logging
import sys
import threading
from collections import defaultdict
from datetime import datetime
from typing import Optional

from .core import utcnow


class Metrics:
    """Minimal thread-safe metrics registry with Prometheus text exposition."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._hist: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = defaultdict(list)

    @staticmethod
    def _key(name: str, labels: Optional[dict[str, str]]):
        return name, tuple(sorted((str(k), str(v)) for k, v in (labels or {}).items()))

    def inc(self, name: str, amount: float = 1.0, labels: Optional[dict[str, str]] = None) -> None:
        with self._lock:
            self._counters[self._key(name, labels)] += amount

    def set(self, name: str, value: float, labels: Optional[dict[str, str]] = None) -> None:
        with self._lock:
            self._gauges[self._key(name, labels)] = float(value)

    def observe(self, name: str, value: float, labels: Optional[dict[str, str]] = None) -> None:
        with self._lock:
            self._hist[self._key(name, labels)].append(float(value))

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            out: dict[str, float] = {}
            for (name, labels), v in self._counters.items():
                out[self._fmt(name, labels)] = v
            for (name, labels), v in self._gauges.items():
                out[self._fmt(name, labels)] = v
            return out

    @staticmethod
    def _fmt(name: str, labels: tuple[tuple[str, str], ...]) -> str:
        if not labels:
            return name
        return name + "{" + ",".join(f'{k}="{v}"' for k, v in labels) + "}"

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            for (name, labels), v in sorted(self._counters.items()):
                lines.append(f"{self._fmt(name, labels)} {v}")
            for (name, labels), v in sorted(self._gauges.items()):
                lines.append(f"{self._fmt(name, labels)} {v}")
            for (name, labels), values in sorted(self._hist.items()):
                if not values:
                    continue
                s = sorted(values)
                p99 = s[min(len(s) - 1, int(0.99 * len(s)))]
                lines.append(f"{self._fmt(name + '_count', labels)} {len(s)}")
                lines.append(f"{self._fmt(name + '_p99', labels)} {p99}")
        return "\n".join(lines) + "\n"


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str = "breezy-bot") -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": utcnow().isoformat(), "level": record.levelname, "service": self.service,
            "logger": record.name, "message": record.getMessage(),
        }
        if record.exc_info:
            payload["error"] = self.formatException(record.exc_info)
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        return json.dumps(payload, default=str)


def configure_logging(level: int = logging.INFO, redactor=None) -> logging.Logger:
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    if redactor is not None:
        handler.addFilter(redactor)
    root.addHandler(handler)
    return logging.getLogger("breezy_bot")
