from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from kiln_car_index.batts_spall_revoker.service import BattsSpallRevoker
from kiln_car_index.car_gen_controller.contracts import (
    EpochControllerError,
    EpochStateSnapshot,
    GenerationSwitchReceipt,
    StaleEpochError,
)
from kiln_car_index.car_slot_retriever.service import CarSlotRetriever
from kiln_car_index.firing_zone_inv_idx.service import FiringZoneInvertedIndex
from kiln_car_index.kiln_delta_ingestor.contracts import CanonicalKilnCar
from kiln_car_index.kiln_epoch_db import (
    EpochSnapshotMissingError,
    KilnEpochDB,
    StaleEpochConflictError,
)
from kiln_car_index.tunnel_audit_store.service import TunnelAuditStore

DOWNSTREAM_CACHE_MODULES = (
    "firing_zone_inv_idx",
    "car_slot_retriever",
    "tunnel_audit_store",
)


def _digest_cars(cars: Mapping[str, CanonicalKilnCar]) -> str:
    payload = {cid: cars[cid].to_dict() for cid in sorted(cars)}
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class CarGenController:
    """Double-buffer generation switcher with SQLite BEGIN IMMEDIATE optimistic locking."""

    def __init__(
        self,
        epoch_db: KilnEpochDB,
        inverted_index: FiringZoneInvertedIndex,
        retriever: CarSlotRetriever,
        revoker: BattsSpallRevoker,
        audit_store: TunnelAuditStore,
    ) -> None:
        self._db = epoch_db
        self._index = inverted_index
        self._retriever = retriever
        self._revoker = revoker
        self._audit = audit_store
        self._active_cars: dict[str, CanonicalKilnCar] = {}
        self._hydrate_from_db()

    def _hydrate_from_db(self) -> None:
        existing_entries = self._db.load_audit_entries()
        if existing_entries:
            self._audit.load_entries(existing_entries)
        state = self._db.get_control_state()
        if state.current_epoch > 0:
            snap = self._db.get_snapshot(state.current_epoch)
            cars = {
                item["car_id"]: CanonicalKilnCar.from_dict(item)
                for item in snap.cars_payload
            }
            self._active_cars = cars
            self._revoker.restore_records(snap.revokes_payload)
            seg = self._index.build_segment(
                cars=cars.values(),
                epoch=state.current_epoch,
                state_digest=snap.state_digest,
                activate=True,
            )
            self._broadcast_cache_invalidation(seg.config_hash)

    def active_cars(self) -> dict[str, CanonicalKilnCar]:
        return dict(self._active_cars)

    def _broadcast_cache_invalidation(self, active_config_hash: str) -> int:
        cleared = 0
        cleared += self._index.invalidate_cache(retain_hash=active_config_hash)
        cleared += self._retriever.invalidate_cache()
        cleared += self._audit.invalidate_cache(retain_config_hash=active_config_hash)
        return cleared

    def publish_generation(
        self,
        expected_epoch: int,
        cars: Mapping[str, CanonicalKilnCar],
        operator: str = "scheduler",
        note: str = "incremental_publish",
        created_ts: int | None = None,
    ) -> GenerationSwitchReceipt:
        if isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int) or expected_epoch < 0:
            raise EpochControllerError("expected_epoch must be a non-negative integer")
        if not cars:
            raise EpochControllerError("Cannot publish an empty kiln car snapshot")

        ordered_cars = {cid: cars[cid] for cid in sorted(cars)}
        state_digest = _digest_cars(ordered_cars)
        cars_payload = [car.to_dict() for car in ordered_cars.values()]
        revokes_payload = self._revoker.snapshot_records()

        prospective_epoch = expected_epoch + 1
        standby_segment = self._index.build_segment(
            cars=ordered_cars.values(),
            epoch=prospective_epoch,
            state_digest=state_digest,
            activate=False,
        )
        try:
            new_epoch, active_buffer = self._db.commit_publish(
                expected_epoch=expected_epoch,
                config_hash=standby_segment.config_hash,
                state_digest=state_digest,
                cars_payload=cars_payload,
                revokes_payload=revokes_payload,
                operator=operator,
                note=note,
                created_ts=created_ts,
            )
        except StaleEpochConflictError as exc:
            self._index.invalidate_cache(retain_hash=self._index.active_config_hash or None)
            raise StaleEpochError(str(exc)) from exc

        self._active_cars = ordered_cars
        self._index.activate_config(standby_segment.config_hash)
        invalidated_entries = self._broadcast_cache_invalidation(standby_segment.config_hash)
        entry = self._audit.append_event(
            event_type="generation_publish",
            epoch=new_epoch,
            config_hash=standby_segment.config_hash,
            summary={
                "operator": operator,
                "note": note,
                "active_buffer": active_buffer,
                "car_count": len(ordered_cars),
                "state_digest": state_digest,
            },
            created_ts=created_ts,
        )
        self._db.save_audit_entry(entry.to_dict())
        return GenerationSwitchReceipt(
            accepted=True,
            action="publish",
            previous_epoch=expected_epoch,
            new_epoch=new_epoch,
            active_buffer=active_buffer,
            config_hash=standby_segment.config_hash,
            state_digest=state_digest,
            invalidated_modules=DOWNSTREAM_CACHE_MODULES,
            invalidated_entries=invalidated_entries,
            audit_entry_hash=entry.entry_hash,
        )

    def rollback_generation(
        self,
        expected_epoch: int,
        target_epoch: int,
        reason: str = "batts_spall_rollback",
        operator: str = "scheduler",
        created_ts: int | None = None,
    ) -> GenerationSwitchReceipt:
        if isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int) or expected_epoch < 1:
            raise EpochControllerError("expected_epoch must be >= 1 for rollback")
        if isinstance(target_epoch, bool) or not isinstance(target_epoch, int) or target_epoch < 1:
            raise EpochControllerError("target_epoch must be >= 1")
        if target_epoch >= expected_epoch:
            raise EpochControllerError("target_epoch must be strictly less than expected_epoch")
        if not isinstance(reason, str) or not reason.strip():
            raise EpochControllerError("reason must be a non-empty string")

        try:
            target_snap = self._db.get_snapshot(target_epoch)
        except EpochSnapshotMissingError as exc:
            raise EpochControllerError(str(exc)) from exc

        restored_cars = {
            item["car_id"]: CanonicalKilnCar.from_dict(item)
            for item in target_snap.cars_payload
        }
        next_epoch_candidate = expected_epoch + 1
        rebuilt_segment = self._index.build_segment(
            cars=restored_cars.values(),
            epoch=next_epoch_candidate,
            state_digest=target_snap.state_digest,
            activate=False,
        )
        try:
            new_epoch, active_buffer, restored = self._db.commit_rollback(
                expected_epoch=expected_epoch,
                target_epoch=target_epoch,
                new_config_hash=rebuilt_segment.config_hash,
                reason=reason.strip(),
                operator=operator,
                created_ts=created_ts,
            )
        except StaleEpochConflictError as exc:
            self._index.invalidate_cache(retain_hash=self._index.active_config_hash or None)
            raise StaleEpochError(str(exc)) from exc
        except EpochSnapshotMissingError as exc:
            raise EpochControllerError(str(exc)) from exc

        self._active_cars = restored_cars
        self._revoker.restore_records(restored.revokes_payload)
        self._index.activate_config(rebuilt_segment.config_hash)
        invalidated_entries = self._broadcast_cache_invalidation(rebuilt_segment.config_hash)
        entry = self._audit.append_event(
            event_type="generation_rollback",
            epoch=new_epoch,
            config_hash=rebuilt_segment.config_hash,
            summary={
                "operator": operator,
                "reason": reason.strip(),
                "rolled_back_from_epoch": expected_epoch,
                "restored_target_epoch": target_epoch,
                "active_buffer": active_buffer,
                "state_digest": restored.state_digest,
            },
            created_ts=created_ts,
        )
        self._db.save_audit_entry(entry.to_dict())
        return GenerationSwitchReceipt(
            accepted=True,
            action="rollback",
            previous_epoch=expected_epoch,
            new_epoch=new_epoch,
            active_buffer=active_buffer,
            config_hash=rebuilt_segment.config_hash,
            state_digest=restored.state_digest,
            invalidated_modules=DOWNSTREAM_CACHE_MODULES,
            invalidated_entries=invalidated_entries,
            audit_entry_hash=entry.entry_hash,
        )

    def current_state(self) -> EpochStateSnapshot:
        ctrl = self._db.get_control_state()
        idx_stats = self._index.stats()
        return EpochStateSnapshot(
            current_epoch=ctrl.current_epoch,
            active_buffer=ctrl.active_buffer,
            active_config_hash=ctrl.active_config_hash,
            snapshot_count=ctrl.snapshot_count,
            updated_ts=ctrl.updated_ts,
            index_stats={
                "active_config_hash": idx_stats.active_config_hash,
                "cached_segments": idx_stats.cached_segments,
                "cache_hits": idx_stats.cache_hits,
                "cache_misses": idx_stats.cache_misses,
                "invalidation_count": idx_stats.invalidation_count,
            },
            retriever_cache_stats=self._retriever.cache_stats(),
            audit_head_hash=self._audit.head_hash(),
        )
