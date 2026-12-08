import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.batts_spall_revoker import BattsSpallRevoker
from kiln_car_index.car_gen_controller import (
    CarGenController,
    EpochControllerError,
    StaleEpochError,
)
from kiln_car_index.car_slot_retriever import CarSearchQuery, CarSlotRetriever
from kiln_car_index.firing_zone_inv_idx import FiringZoneInvertedIndex
from kiln_car_index.kiln_delta_ingestor import KilnDeltaIngestor
from kiln_car_index.kiln_epoch_db import KilnEpochDB
from kiln_car_index.tunnel_audit_store import TunnelAuditStore


class TestCarGenController(unittest.TestCase):
    def _build_stack(self, db_path: Path):
        db = KilnEpochDB(db_path)
        ingestor = KilnDeltaIngestor()
        revoker = BattsSpallRevoker(alias_resolver=ingestor.resolve_car_id)
        idx = FiringZoneInvertedIndex(zone_weights={"firing_1280": 1.35, "soak_1310": 1.4})
        retriever = CarSlotRetriever(idx, revoker, rrf_k=60)
        audit = TunnelAuditStore()
        ctrl = CarGenController(db, idx, retriever, revoker, audit)
        return db, ingestor, revoker, idx, retriever, audit, ctrl

    def _make_cars(self, ingestor: KilnDeltaIngestor, extra_zone: str = "firing_1280", seq: int = 1):
        events = [
            {
                "event_id": f"ev-1-{seq}",
                "car_alias": "KC-001",
                "kiln_track": "TK-A",
                "slot_index": 1,
                "firing_zone": extra_zone,
                "atmosphere": "reduction",
                "batts_spec": "SiC-420x380x18",
                "load_weight_kg": 1350.0,
                "ware_density_g_cm3": 2.42,
                "zone_temps_c": [650.0, 1280.0],
                "logical_seq": seq,
                "updated_ts": 1000 + seq,
            }
        ]
        return ingestor.ingest(events).cars

    def test_stale_epoch_commit_rejected_under_begin_immediate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, ingestor, _, _, _, _, ctrl = self._build_stack(Path(tmp) / "epoch.sqlite")
            try:
                cars1 = self._make_cars(ingestor, seq=1)
                r1 = ctrl.publish_generation(expected_epoch=0, cars=cars1, note="v1")
                self.assertEqual(r1.new_epoch, 1)

                cars2 = self._make_cars(ingestor, extra_zone="soak_1310", seq=2)
                r2 = ctrl.publish_generation(expected_epoch=1, cars=cars2, note="v2")
                self.assertEqual(r2.new_epoch, 2)

                with self.assertRaises(StaleEpochError):
                    ctrl.publish_generation(expected_epoch=1, cars=cars2, note="stale_v2")
                self.assertEqual(ctrl.current_state().current_epoch, 2)
            finally:
                db.close()

    def test_double_buffer_toggles_and_monotonic_epoch(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, ingestor, _, _, _, _, ctrl = self._build_stack(Path(tmp) / "buf.sqlite")
            try:
                cars = self._make_cars(ingestor, seq=1)
                r1 = ctrl.publish_generation(expected_epoch=0, cars=cars)
                r2 = ctrl.publish_generation(expected_epoch=1, cars=cars)
                r3 = ctrl.publish_generation(expected_epoch=2, cars=cars)
                self.assertEqual(r1.active_buffer, "slot_b")
                self.assertEqual(r2.active_buffer, "slot_a")
                self.assertEqual(r3.active_buffer, "slot_b")
                self.assertEqual((r1.new_epoch, r2.new_epoch, r3.new_epoch), (1, 2, 3))
            finally:
                db.close()

    def test_epoch_switch_invalidates_all_downstream_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, ingestor, _, idx, retriever, audit, ctrl = self._build_stack(Path(tmp) / "cache.sqlite")
            try:
                cars1 = self._make_cars(ingestor, extra_zone="firing_1280", seq=1)
                r1 = ctrl.publish_generation(expected_epoch=0, cars=cars1)
                q = CarSearchQuery(query_zones=("firing_1280",), target_density=2.42, query_ts=2000)
                retriever.search(q)
                retriever.search(q)
                idx.query_candidates(["firing_1280"])
                audit.cached_view(r1.config_hash)
                self.assertEqual(retriever.cache_stats()["cached_queries"], 1)

                cars2 = self._make_cars(ingestor, extra_zone="soak_1310", seq=2)
                r2 = ctrl.publish_generation(expected_epoch=1, cars=cars2)
                self.assertEqual(
                    r2.invalidated_modules,
                    ("firing_zone_inv_idx", "car_slot_retriever", "tunnel_audit_store"),
                )
                self.assertEqual(retriever.cache_stats()["cached_queries"], 0)
                self.assertEqual(idx.stats().cached_segments, 1)
                self.assertFalse(audit.cached_view(r2.config_hash)["cache_hit"])
            finally:
                db.close()

    def test_rollback_restores_snapshot_and_advances_epoch(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, ingestor, revoker, _, retriever, _, ctrl = self._build_stack(Path(tmp) / "rb.sqlite")
            try:
                cars1 = self._make_cars(ingestor, extra_zone="firing_1280", seq=1)
                r1 = ctrl.publish_generation(expected_epoch=0, cars=cars1, note="clean")

                revoker.register_revoke("spall-bad", "KC-001", "batts_spall", 1500, 3000, epoch=2)
                cars2 = self._make_cars(ingestor, extra_zone="soak_1310", seq=2)
                r2 = ctrl.publish_generation(expected_epoch=1, cars=cars2, note="faulty")
                self.assertEqual(r2.new_epoch, 2)

                rb = ctrl.rollback_generation(expected_epoch=2, target_epoch=1, reason="batts_spall")
                self.assertEqual(rb.action, "rollback")
                self.assertEqual(rb.new_epoch, 3)
                self.assertEqual(rb.state_digest, r1.state_digest)
                self.assertFalse(revoker.is_blocked("KC-001", 2000))
                res = retriever.search(
                    CarSearchQuery(query_zones=("firing_1280",), target_density=2.42, query_ts=2000)
                )
                self.assertEqual([c.car_id for c in res.candidates], ["KC-001"])
            finally:
                db.close()

    def test_sqlite_wal_persistence_rehydrates_on_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "wal_rehydrate.sqlite"
            db1, ingestor1, _, _, _, _, ctrl1 = self._build_stack(db_file)
            cars = self._make_cars(ingestor1, seq=1)
            r1 = ctrl1.publish_generation(expected_epoch=0, cars=cars, note="persisted")
            db1.close()

            db2, _, _, idx2, _, audit2, ctrl2 = self._build_stack(db_file)
            try:
                state = ctrl2.current_state()
                self.assertEqual(state.current_epoch, 1)
                self.assertEqual(state.active_config_hash, r1.config_hash)
                self.assertEqual(idx2.get_segment().epoch, 1)
                self.assertTrue(audit2.verify_chain().valid)
            finally:
                db2.close()

    def test_invalid_rollback_bounds_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, ingestor, _, _, _, _, ctrl = self._build_stack(Path(tmp) / "err.sqlite")
            try:
                cars = self._make_cars(ingestor, seq=1)
                ctrl.publish_generation(expected_epoch=0, cars=cars)
                with self.assertRaises(EpochControllerError):
                    ctrl.rollback_generation(expected_epoch=1, target_epoch=1, reason="invalid")
                with self.assertRaises(EpochControllerError):
                    ctrl.rollback_generation(expected_epoch=2, target_epoch=99, reason="missing")
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
