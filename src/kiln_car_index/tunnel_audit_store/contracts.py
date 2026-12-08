from __future__ import annotations

from dataclasses import dataclass
from typing import Any

GENESIS_HASH = "0" * 64


class AuditStoreError(ValueError):
    """Raised when an audit ledger operation or verification fails validation."""


@dataclass(frozen=True)
class AuditLedgerEntry:
    seq: int
    event_type: str
    epoch: int
    config_hash: str
    payload_digest: str
    prev_hash: str
    entry_hash: str
    created_ts: int
    summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_type": self.event_type,
            "epoch": self.epoch,
            "config_hash": self.config_hash,
            "payload_digest": self.payload_digest,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "created_ts": self.created_ts,
            "summary": dict(self.summary),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> AuditLedgerEntry:
        if not isinstance(payload, dict):
            raise AuditStoreError("Audit entry payload must be a JSON object")
        return cls(
            seq=int(payload["seq"]),
            event_type=str(payload["event_type"]),
            epoch=int(payload["epoch"]),
            config_hash=str(payload["config_hash"]),
            payload_digest=str(payload["payload_digest"]),
            prev_hash=str(payload["prev_hash"]),
            entry_hash=str(payload["entry_hash"]),
            created_ts=int(payload["created_ts"]),
            summary=dict(payload.get("summary") or {}),
        )


@dataclass(frozen=True)
class ChainVerifyResult:
    valid: bool
    total_entries: int
    broken_seq: int | None
    head_hash: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "total_entries": self.total_entries,
            "broken_seq": self.broken_seq,
            "head_hash": self.head_hash,
            "detail": self.detail,
        }
