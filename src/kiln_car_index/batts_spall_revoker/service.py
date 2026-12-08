from __future__ import annotations

from typing import Callable, Iterable

from kiln_car_index.batts_spall_revoker.contracts import (
    BattsSpallRevoke,
    HalfOpenIntervalError,
    RevokeCheckResult,
)


def merge_half_open_windows(windows: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping or adjacent half-open [start, end) intervals without gaps."""
    validated: list[tuple[int, int]] = []
    for start_ts, end_ts in windows:
        if start_ts >= end_ts:
            raise HalfOpenIntervalError(f"Invalid interval [{start_ts}, {end_ts})")
        validated.append((start_ts, end_ts))
    if not validated:
        return []
    validated.sort(key=lambda item: (item[0], item[1]))
    merged: list[tuple[int, int]] = [validated[0]]
    for start_ts, end_ts in validated[1:]:
        prev_start, prev_end = merged[-1]
        if start_ts <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end_ts))
        else:
            merged.append((start_ts, end_ts))
    return merged


class BattsSpallRevoker:
    """Tombstone and half-open [start, end) maintenance window manager for batts spall incidents."""

    def __init__(self, alias_resolver: Callable[[str], str] | None = None) -> None:
        self._alias_resolver = alias_resolver
        self._records: dict[str, BattsSpallRevoke] = {}
        self._by_car: dict[str, list[str]] = {}

    def _resolve(self, car_id: str) -> str:
        cleaned = car_id.strip()
        if not cleaned:
            raise HalfOpenIntervalError("car_id must not be empty")
        if self._alias_resolver is not None:
            return self._alias_resolver(cleaned)
        return cleaned

    def register_revoke(
        self,
        revoke_id: str,
        car_id: str,
        reason: str,
        start_ts: int,
        end_ts: int,
        epoch: int = 0,
        severity: str = "critical",
    ) -> BattsSpallRevoke:
        canonical_car = self._resolve(car_id)
        record = BattsSpallRevoke(
            revoke_id=revoke_id,
            car_id=canonical_car,
            reason=reason,
            start_ts=start_ts,
            end_ts=end_ts,
            epoch=epoch,
            severity=severity,
        )
        existing = self._records.get(record.revoke_id)
        if existing is not None:
            self._remove_index(existing)
        self._records[record.revoke_id] = record
        self._by_car.setdefault(canonical_car, []).append(record.revoke_id)
        return record

    def register_from_dict(self, payload: dict, default_epoch: int = 0) -> BattsSpallRevoke:
        parsed = BattsSpallRevoke.from_dict(payload, default_epoch=default_epoch)
        return self.register_revoke(
            revoke_id=parsed.revoke_id,
            car_id=parsed.car_id,
            reason=parsed.reason,
            start_ts=parsed.start_ts,
            end_ts=parsed.end_ts,
            epoch=parsed.epoch,
            severity=parsed.severity,
        )

    def _remove_index(self, record: BattsSpallRevoke) -> None:
        ids = self._by_car.get(record.car_id, [])
        if record.revoke_id in ids:
            ids.remove(record.revoke_id)
        if not ids and record.car_id in self._by_car:
            self._by_car.pop(record.car_id, None)

    def remove_revoke(self, revoke_id: str) -> bool:
        existing = self._records.pop(revoke_id, None)
        if existing is None:
            return False
        self._remove_index(existing)
        return True

    def rollback_above_epoch(self, target_epoch: int) -> list[str]:
        removed: list[str] = []
        for rev_id, rec in sorted(list(self._records.items())):
            if rec.epoch > target_epoch:
                self.remove_revoke(rev_id)
                removed.append(rev_id)
        return removed

    def list_revokes(
        self,
        car_id: str | None = None,
        max_epoch: int | None = None,
    ) -> list[BattsSpallRevoke]:
        if car_id is not None:
            canonical = self._resolve(car_id)
            ids = self._by_car.get(canonical, [])
            items = [self._records[rid] for rid in ids if rid in self._records]
        else:
            items = list(self._records.values())
        if max_epoch is not None:
            items = [rec for rec in items if rec.epoch <= max_epoch]
        items.sort(key=lambda r: (r.start_ts, r.end_ts, r.revoke_id))
        return items

    def check_car(
        self,
        car_id: str,
        query_ts: int,
        max_epoch: int | None = None,
    ) -> RevokeCheckResult:
        if isinstance(query_ts, bool) or not isinstance(query_ts, int) or query_ts < 0:
            raise HalfOpenIntervalError("query_ts must be a non-negative integer")
        canonical = self._resolve(car_id)
        matched = tuple(
            rec
            for rec in self.list_revokes(car_id=canonical, max_epoch=max_epoch)
            if rec.contains_ts(query_ts)
        )
        return RevokeCheckResult(
            car_id=canonical,
            query_ts=query_ts,
            blocked=bool(matched),
            matched_revokes=matched,
        )

    def is_blocked(
        self,
        car_id: str,
        query_ts: int,
        max_epoch: int | None = None,
    ) -> bool:
        return self.check_car(car_id, query_ts, max_epoch=max_epoch).blocked

    def merged_windows(
        self,
        car_id: str,
        max_epoch: int | None = None,
    ) -> list[tuple[int, int]]:
        records = self.list_revokes(car_id=car_id, max_epoch=max_epoch)
        return merge_half_open_windows((r.start_ts, r.end_ts) for r in records)

    def total_blocked_duration(
        self,
        car_id: str,
        max_epoch: int | None = None,
    ) -> int:
        return sum(end_ts - start_ts for start_ts, end_ts in self.merged_windows(car_id, max_epoch=max_epoch))

    def snapshot_records(self) -> list[dict]:
        return [rec.to_dict() for rec in self.list_revokes()]

    def restore_records(self, records: Iterable[dict]) -> int:
        self._records.clear()
        self._by_car.clear()
        count = 0
        for item in records:
            self.register_from_dict(item)
            count += 1
        return count
