from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from kiln_car_index.batts_spall_revoker.service import BattsSpallRevoker
from kiln_car_index.car_gen_controller.service import CarGenController
from kiln_car_index.car_slot_retriever.contracts import CarSearchQuery
from kiln_car_index.car_slot_retriever.service import CarSlotRetriever
from kiln_car_index.firing_zone_inv_idx.service import FiringZoneInvertedIndex
from kiln_car_index.kiln_delta_ingestor.contracts import CanonicalKilnCar, KilnDeltaError
from kiln_car_index.kiln_delta_ingestor.service import KilnDeltaIngestor
from kiln_car_index.kiln_epoch_db import KilnEpochDB
from kiln_car_index.kiln_eval_harness.service import KilnEvalHarness
from kiln_car_index.kiln_yield_ranker.service import KilnYieldRanker
from kiln_car_index.tunnel_audit_store.service import TunnelAuditStore


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _load_json_file(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


class KilnCarOrchestrator:
    """Unified service coordinator wiring all 8 kiln indexing subsystems."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        seed_path: str | Path | None = None,
        audit_export_path: str | Path | None = None,
        auto_bootstrap: bool = True,
    ) -> None:
        root = _project_root()
        resolved_policy = Path(
            policy_path or os.environ.get("KILN_POLICY_PATH") or (root / "configs" / "kiln_index_policy.json")
        )
        if not resolved_policy.is_absolute():
            resolved_policy = root / resolved_policy
        resolved_seed = Path(
            seed_path or os.environ.get("KILN_CAR_SEED_PATH") or (root / "configs" / "tunnel_car_seed.json")
        )
        if not resolved_seed.is_absolute():
            resolved_seed = root / resolved_seed

        self._policy = _load_json_file(resolved_policy) if resolved_policy.is_file() else {}
        self._seed = _load_json_file(resolved_seed) if resolved_seed.is_file() else {}
        self._db_path = Path(
            db_path or os.environ.get("KILN_DB_PATH") or "/tmp/kiln_car_index/kiln_epoch.sqlite"
        )
        self._audit_export_path = (
            Path(audit_export_path)
            if audit_export_path
            else (
                Path(os.environ["KILN_AUDIT_EXPORT_PATH"])
                if os.environ.get("KILN_AUDIT_EXPORT_PATH")
                else None
            )
        )

        self.db = KilnEpochDB(self._db_path)
        self.ingestor = KilnDeltaIngestor(alias_clusters=self._seed.get("alias_clusters", []))
        self.revoker = BattsSpallRevoker(alias_resolver=self.ingestor.resolve_car_id)
        self.inverted_index = FiringZoneInvertedIndex(
            policy_version=str(self._policy.get("policy_version", "kiln-index-v1")),
            zone_weights=self._policy.get("zone_weights", {}),
        )
        self.retriever = CarSlotRetriever(
            inverted_index=self.inverted_index,
            revoker=self.revoker,
            rrf_k=int(self._policy.get("rrf_k", 60)),
            density_bandwidth=float(self._policy.get("density_bandwidth", 0.35)),
            max_car_load_kg=float(self._policy.get("max_car_load_kg", 2400.0)),
        )
        self.ranker = KilnYieldRanker(
            temperature_scale=float(self._policy.get("temperature_scale", 1.25)),
        )
        self.audit_store = TunnelAuditStore()
        self.controller = CarGenController(
            epoch_db=self.db,
            inverted_index=self.inverted_index,
            retriever=self.retriever,
            revoker=self.revoker,
            audit_store=self.audit_store,
        )
        self.eval_harness = KilnEvalHarness(default_k=int(self._policy.get("eval_k", 5)))
        self._staged_cars: dict[str, CanonicalKilnCar] = self.controller.active_cars()

        if auto_bootstrap and self.db.get_control_state().current_epoch == 0:
            seed_events = self._seed.get("seed_cars", [])
            if seed_events:
                report = self.ingestor.ingest(seed_events)
                self._staged_cars = report.cars
                self.controller.publish_generation(
                    expected_epoch=0,
                    cars=report.cars,
                    operator="bootstrap",
                    note="initial_tunnel_car_seed",
                )

    def close(self) -> None:
        self.db.close()

    def ingest_delta_events(
        self,
        raw_events: list[dict[str, Any]],
        merge_with_active: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(raw_events, list) or not raw_events:
            raise KilnDeltaError("events must be a non-empty list")
        base = self.controller.active_cars() if merge_with_active else None
        report = self.ingestor.ingest(raw_events, base_cars=base)
        self._staged_cars = report.cars
        summary = report.to_summary()
        summary["staged_car_count"] = len(self._staged_cars)
        return summary

    def publish_events(
        self,
        expected_epoch: int,
        raw_events: list[dict[str, Any]] | None = None,
        operator: str = "scheduler",
        note: str = "incremental_publish",
    ) -> dict[str, Any]:
        if raw_events is not None:
            if not isinstance(raw_events, list) or not raw_events:
                raise KilnDeltaError("events must be a non-empty list when provided")
            base = self.controller.active_cars()
            report = self.ingestor.ingest(raw_events, base_cars=base)
            target_cars = report.cars
            self._staged_cars = target_cars
        else:
            target_cars = self._staged_cars or self.controller.active_cars()
        receipt = self.controller.publish_generation(
            expected_epoch=expected_epoch,
            cars=target_cars,
            operator=operator,
            note=note,
        )
        result = receipt.to_dict()
        if self._audit_export_path is not None:
            result["audit_export"] = self.audit_store.export_atomic_json(self._audit_export_path)
        return result

    def register_batts_revoke(self, payload: dict[str, Any]) -> dict[str, Any]:
        state = self.db.get_control_state()
        record = self.revoker.register_from_dict(payload, default_epoch=state.current_epoch)
        self.retriever.invalidate_cache()
        entry = self.audit_store.append_event(
            event_type="batts_spall_revoke",
            epoch=state.current_epoch,
            config_hash=state.active_config_hash,
            summary=record.to_dict(),
        )
        self.db.save_audit_entry(entry.to_dict())
        return {
            "revoke": record.to_dict(),
            "active_epoch": state.current_epoch,
            "audit_entry_hash": entry.entry_hash,
        }

    def rollback_epoch(
        self,
        expected_epoch: int,
        target_epoch: int,
        reason: str = "batts_spall_rollback",
        operator: str = "scheduler",
    ) -> dict[str, Any]:
        receipt = self.controller.rollback_generation(
            expected_epoch=expected_epoch,
            target_epoch=target_epoch,
            reason=reason,
            operator=operator,
        )
        self._staged_cars = self.controller.active_cars()
        result = receipt.to_dict()
        if self._audit_export_path is not None:
            result["audit_export"] = self.audit_store.export_atomic_json(self._audit_export_path)
        return result

    def search_cars(self, payload: dict[str, Any]) -> dict[str, Any]:
        query = CarSearchQuery.from_dict(payload)
        retrieval = self.retriever.search(query)
        ranked = self.ranker.rank_candidates(retrieval.candidates)
        return {
            "epoch": retrieval.epoch,
            "config_hash": retrieval.config_hash,
            "query_ts": retrieval.query_ts,
            "cache_hit": retrieval.cache_hit,
            "total_candidates_before_filter": retrieval.total_candidates_before_filter,
            "filtered_revoked_cars": list(retrieval.filtered_revoked_cars),
            "candidates": [c.to_dict() for c in retrieval.candidates],
            "ranked_cars": [r.to_dict() for r in ranked],
        }

    def get_epoch_state(self) -> dict[str, Any]:
        return self.controller.current_state().to_dict()

    def evaluate_harness(self, cases: list[dict[str, Any]], k: int | None = None) -> dict[str, Any]:
        if not isinstance(cases, list):
            raise ValueError("cases must be a list")
        report = self.eval_harness.evaluate(cases, k=k)
        return report.to_dict()

    def get_audit_chain(self) -> dict[str, Any]:
        state = self.db.get_control_state()
        verify = self.audit_store.verify_chain()
        view = self.audit_store.cached_view(state.active_config_hash)
        return {
            "verify": verify.to_dict(),
            "cached_view": view,
            "entries": [e.to_dict() for e in self.audit_store.list_entries()],
        }
