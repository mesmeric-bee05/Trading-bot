"""Kill switch: persisted, fail-closed, independent of strategy processes."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..core import ensure_utc, utcnow


@dataclass
class KillSwitchState:
    active: bool = False
    scope: str = "GLOBAL"          # GLOBAL | VENUE | SYMBOL | STRATEGY
    target: Optional[str] = None   # venue/symbol/strategy when scope is not GLOBAL
    reason: str = ""
    operator: str = ""
    ts: Optional[str] = None


class KillSwitch:
    """File-backed switch. Any process can read it on every order.

    Fail closed: if the state file exists but cannot be parsed, the switch is
    treated as ACTIVE. Trigger and reset are written atomically.
    """

    def __init__(self, path: str | Path = "data/KILL_SWITCH.json") -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def status(self) -> KillSwitchState:
        if not self.path.exists():
            return KillSwitchState(active=False)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            st = KillSwitchState(**{k: raw.get(k) for k in KillSwitchState.__dataclass_fields__})
            if st.active and st.ts is not None:
                ensure_utc(datetime.fromisoformat(st.ts))
            return st
        except Exception:  # noqa: BLE001 - corrupt file is treated as active
            return KillSwitchState(active=True, scope="GLOBAL",
                                   reason="corrupt kill switch state; failing closed")

    def trigger(self, operator: str, reason: str, scope: str = "GLOBAL",
                target: Optional[str] = None) -> KillSwitchState:
        if scope not in {"GLOBAL", "VENUE", "SYMBOL", "STRATEGY"}:
            raise ValueError("invalid kill switch scope")
        if not operator or not reason:
            raise ValueError("operator and reason are required to trigger the kill switch")
        st = KillSwitchState(active=True, scope=scope, target=target, reason=reason,
                             operator=operator, ts=utcnow().isoformat())
        self._write(st)
        return st

    def reset(self, operator: str, reason: str = "") -> KillSwitchState:
        if not operator:
            raise ValueError("operator is required to reset the kill switch")
        st = KillSwitchState(active=False, reason=f"reset by {operator}: {reason}".strip(),
                             operator=operator, ts=utcnow().isoformat())
        self._write(st)
        return st

    def is_blocked(self, venue: Optional[str] = None, symbol: Optional[str] = None,
                   strategy_id: Optional[str] = None) -> bool:
        st = self.status()
        if not st.active:
            return False
        if st.scope == "GLOBAL":
            return True
        if st.scope == "VENUE":
            return venue == st.target
        if st.scope == "SYMBOL":
            return symbol == st.target
        if st.scope == "STRATEGY":
            return strategy_id == st.target
        return True

    def _write(self, st: KillSwitchState) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(st), indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
