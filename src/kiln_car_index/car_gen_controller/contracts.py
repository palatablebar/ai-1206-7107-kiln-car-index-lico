from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class EpochControllerError(ValueError):
    """Raised when generation publish or rollback validation fails."""


class StaleEpochError(EpochControllerError):
    """Raised when an optimistic expected_epoch lock check fails."""


@dataclass(frozen=True)
class GenerationSwitchReceipt:
    accepted: bool
    action: str
    previous_epoch: int
    new_epoch: int
    active_buffer: str
    config_hash: str
    state_digest: str
    invalidated_modules: tuple[str, ...]
    invalidated_entries: int
    audit_entry_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "action": self.action,
            "previous_epoch": self.previous_epoch,
            "new_epoch": self.new_epoch,
            "active_buffer": self.active_buffer,
            "config_hash": self.config_hash,
            "state_digest": self.state_digest,
            "invalidated_modules": list(self.invalidated_modules),
            "invalidated_entries": self.invalidated_entries,
            "audit_entry_hash": self.audit_entry_hash,
        }


@dataclass(frozen=True)
class EpochStateSnapshot:
    current_epoch: int
    active_buffer: str
    active_config_hash: str
    snapshot_count: int
    updated_ts: int
    index_stats: dict[str, Any]
    retriever_cache_stats: dict[str, int]
    audit_head_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_epoch": self.current_epoch,
            "active_buffer": self.active_buffer,
            "active_config_hash": self.active_config_hash,
            "snapshot_count": self.snapshot_count,
            "updated_ts": self.updated_ts,
            "index_stats": dict(self.index_stats),
            "retriever_cache_stats": dict(self.retriever_cache_stats),
            "audit_head_hash": self.audit_head_hash,
        }
