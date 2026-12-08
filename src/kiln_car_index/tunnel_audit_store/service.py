from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any, Iterable

from kiln_car_index.tunnel_audit_store.contracts import (
    GENESIS_HASH,
    AuditLedgerEntry,
    AuditStoreError,
    ChainVerifyResult,
)


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """Persist JSON atomically via temp file + fsync + os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return dest


def _compute_payload_digest(summary: dict[str, Any]) -> str:
    canonical = json.dumps(summary, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _compute_entry_hash(
    seq: int,
    event_type: str,
    epoch: int,
    config_hash: str,
    payload_digest: str,
    prev_hash: str,
    created_ts: int,
) -> str:
    raw = "|".join(
        [
            str(seq),
            event_type,
            str(epoch),
            config_hash,
            payload_digest,
            prev_hash,
            str(created_ts),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class TunnelAuditStore:
    """SHA-256 hash-chained audit ledger with config_hash-bound summary cache."""

    def __init__(self) -> None:
        self._entries: list[AuditLedgerEntry] = []
        self._summary_cache: dict[str, dict[str, Any]] = {}
        self._active_config_hash: str = ""
        self._invalidation_count: int = 0

    def head_hash(self) -> str:
        if not self._entries:
            return GENESIS_HASH
        return self._entries[-1].entry_hash

    def append_event(
        self,
        event_type: str,
        epoch: int,
        config_hash: str,
        summary: dict[str, Any] | None = None,
        created_ts: int | None = None,
    ) -> AuditLedgerEntry:
        clean_type = str(event_type).strip()
        if not clean_type:
            raise AuditStoreError("event_type must not be empty")
        if epoch < 0:
            raise AuditStoreError("epoch must be >= 0")
        clean_cfg = str(config_hash).strip()
        if not clean_cfg:
            raise AuditStoreError("config_hash must not be empty")
        ts = int(time.time()) if created_ts is None else int(created_ts)
        seq = len(self._entries) + 1
        prev = self.head_hash()
        payload = dict(summary or {})
        payload_digest = _compute_payload_digest(payload)
        entry_hash = _compute_entry_hash(
            seq=seq,
            event_type=clean_type,
            epoch=epoch,
            config_hash=clean_cfg,
            payload_digest=payload_digest,
            prev_hash=prev,
            created_ts=ts,
        )
        entry = AuditLedgerEntry(
            seq=seq,
            event_type=clean_type,
            epoch=epoch,
            config_hash=clean_cfg,
            payload_digest=payload_digest,
            prev_hash=prev,
            entry_hash=entry_hash,
            created_ts=ts,
            summary=payload,
        )
        self._entries.append(entry)
        self._active_config_hash = clean_cfg
        self._summary_cache.pop(clean_cfg, None)
        return entry

    def load_entries(self, entries: Iterable[AuditLedgerEntry | dict[str, Any]]) -> None:
        loaded: list[AuditLedgerEntry] = []
        for item in entries:
            if isinstance(item, AuditLedgerEntry):
                loaded.append(item)
            else:
                loaded.append(AuditLedgerEntry.from_dict(item))
        self._entries = loaded
        self._summary_cache.clear()
        self._active_config_hash = loaded[-1].config_hash if loaded else ""

    def list_entries(self) -> list[AuditLedgerEntry]:
        return list(self._entries)

    def invalidate_cache(self, retain_config_hash: str | None = None) -> int:
        if retain_config_hash is None:
            cleared = len(self._summary_cache)
            self._summary_cache.clear()
        else:
            stale = [k for k in self._summary_cache if k != retain_config_hash]
            cleared = len(stale)
            for key in stale:
                self._summary_cache.pop(key, None)
            self._active_config_hash = retain_config_hash
        self._invalidation_count += 1
        return cleared

    def cached_view(self, config_hash: str | None = None) -> dict[str, Any]:
        target = config_hash or self._active_config_hash or "empty"
        if target in self._summary_cache:
            cached = dict(self._summary_cache[target])
            cached["cache_hit"] = True
            return cached
        matched = [e for e in self._entries if target == "empty" or e.config_hash == target]
        verify = self.verify_chain()
        view = {
            "config_hash": target,
            "entry_count": len(self._entries),
            "matching_config_entries": len(matched),
            "head_hash": self.head_hash(),
            "chain_valid": verify.valid,
            "invalidation_count": self._invalidation_count,
            "cache_hit": False,
        }
        self._summary_cache[target] = dict(view)
        return view

    def verify_chain(self) -> ChainVerifyResult:
        expected_prev = GENESIS_HASH
        for idx, entry in enumerate(self._entries, start=1):
            if entry.seq != idx:
                return ChainVerifyResult(
                    valid=False,
                    total_entries=len(self._entries),
                    broken_seq=idx,
                    head_hash=self.head_hash(),
                    detail=f"Sequence mismatch at index {idx}: got {entry.seq}",
                )
            if entry.prev_hash != expected_prev:
                return ChainVerifyResult(
                    valid=False,
                    total_entries=len(self._entries),
                    broken_seq=idx,
                    head_hash=self.head_hash(),
                    detail=f"prev_hash mismatch at seq {idx}",
                )
            actual_payload_digest = _compute_payload_digest(entry.summary)
            if actual_payload_digest != entry.payload_digest:
                return ChainVerifyResult(
                    valid=False,
                    total_entries=len(self._entries),
                    broken_seq=idx,
                    head_hash=self.head_hash(),
                    detail=f"payload_digest mismatch at seq {idx}",
                )
            actual_entry_hash = _compute_entry_hash(
                seq=entry.seq,
                event_type=entry.event_type,
                epoch=entry.epoch,
                config_hash=entry.config_hash,
                payload_digest=entry.payload_digest,
                prev_hash=entry.prev_hash,
                created_ts=entry.created_ts,
            )
            if actual_entry_hash != entry.entry_hash:
                return ChainVerifyResult(
                    valid=False,
                    total_entries=len(self._entries),
                    broken_seq=idx,
                    head_hash=self.head_hash(),
                    detail=f"entry_hash mismatch at seq {idx}",
                )
            expected_prev = entry.entry_hash
        return ChainVerifyResult(
            valid=True,
            total_entries=len(self._entries),
            broken_seq=None,
            head_hash=self.head_hash(),
            detail="SHA-256 audit chain verified",
        )

    def export_atomic_json(self, target_path: str | Path) -> dict[str, Any]:
        verify = self.verify_chain()
        payload = {
            "chain_verify": verify.to_dict(),
            "entries": [e.to_dict() for e in self._entries],
        }
        dest = atomic_write_json(target_path, payload)
        return {
            "export_path": str(dest),
            "total_entries": len(self._entries),
            "chain_valid": verify.valid,
            "head_hash": verify.head_hash,
        }
