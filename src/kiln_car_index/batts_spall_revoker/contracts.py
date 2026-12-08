from __future__ import annotations

from dataclasses import dataclass
from typing import Any

ALLOWED_SEVERITIES = frozenset({"critical", "major", "maintenance"})


class HalfOpenIntervalError(ValueError):
    """Raised when a batts spall or kiln maintenance window violates [start, end)."""


@dataclass(frozen=True)
class BattsSpallRevoke:
    revoke_id: str
    car_id: str
    reason: str
    start_ts: int
    end_ts: int
    epoch: int = 0
    severity: str = "critical"

    def __post_init__(self) -> None:
        if not isinstance(self.revoke_id, str) or not self.revoke_id.strip():
            raise HalfOpenIntervalError("revoke_id must be a non-empty string")
        if not isinstance(self.car_id, str) or not self.car_id.strip():
            raise HalfOpenIntervalError("car_id must be a non-empty string")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise HalfOpenIntervalError("reason must be a non-empty string")
        if isinstance(self.start_ts, bool) or not isinstance(self.start_ts, int):
            raise HalfOpenIntervalError("start_ts must be an integer")
        if isinstance(self.end_ts, bool) or not isinstance(self.end_ts, int):
            raise HalfOpenIntervalError("end_ts must be an integer")
        if self.start_ts < 0 or self.end_ts < 0:
            raise HalfOpenIntervalError("Window bounds must be >= 0")
        if self.start_ts >= self.end_ts:
            raise HalfOpenIntervalError(
                f"Half-open window requires start_ts < end_ts, got [{self.start_ts}, {self.end_ts})"
            )
        if isinstance(self.epoch, bool) or not isinstance(self.epoch, int) or self.epoch < 0:
            raise HalfOpenIntervalError("epoch must be a non-negative integer")
        if self.severity not in ALLOWED_SEVERITIES:
            raise HalfOpenIntervalError(f"Unsupported severity '{self.severity}'")

    def contains_ts(self, query_ts: int) -> bool:
        return self.start_ts <= query_ts < self.end_ts

    def duration(self) -> int:
        return self.end_ts - self.start_ts

    def to_dict(self) -> dict[str, Any]:
        return {
            "revoke_id": self.revoke_id,
            "car_id": self.car_id,
            "reason": self.reason,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "epoch": self.epoch,
            "severity": self.severity,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any], default_epoch: int = 0) -> BattsSpallRevoke:
        if not isinstance(payload, dict):
            raise HalfOpenIntervalError("Revoke record must be a JSON object")
        return cls(
            revoke_id=str(payload.get("revoke_id", "")).strip(),
            car_id=str(payload.get("car_id", "")).strip(),
            reason=str(payload.get("reason", "")).strip(),
            start_ts=payload.get("start_ts"),
            end_ts=payload.get("end_ts"),
            epoch=payload.get("epoch", default_epoch),
            severity=str(payload.get("severity", "critical")).strip().lower(),
        )


@dataclass(frozen=True)
class RevokeCheckResult:
    car_id: str
    query_ts: int
    blocked: bool
    matched_revokes: tuple[BattsSpallRevoke, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "car_id": self.car_id,
            "query_ts": self.query_ts,
            "blocked": self.blocked,
            "matched_revokes": [item.to_dict() for item in self.matched_revokes],
        }
