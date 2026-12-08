import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.batts_spall_revoker import BattsSpallRevoker
from kiln_car_index.car_slot_retriever import (
    CarSearchQuery,
    CarSlotRetriever,
    RetrieverQueryError,
    compute_density_compatibility,
)
from kiln_car_index.firing_zone_inv_idx import FiringZoneInvertedIndex
from kiln_car_index.kiln_delta_ingestor import KilnDeltaIngestor


class TestCarSlotRetriever(unittest.TestCase):
    def _setup_components(self):
        events = [
            {
                "event_id": "s1",
                "car_alias": "KC-001",
                "kiln_track": "TK-A",
                "slot_index": 1,
                "firing_zone": "firing_1280",
                "atmosphere": "reduction",
                "batts_spec": "SiC-420x380x18",
                "load_weight_kg": 1350.0,
                "ware_density_g_cm3": 2.42,
                "zone_temps_c": [650.0, 1280.0],
                "logical_seq": 1,
                "updated_ts": 1000,
            },
            {
                "event_id": "s2",
                "car_alias": "KC-002",
                "kiln_track": "TK-A",
                "slot_index": 2,
                "firing_zone": "firing_1280",
                "atmosphere": "reduction",
                "batts_spec": "SiC-420x380x18",
                "load_weight_kg": 1480.0,
                "ware_density_g_cm3": 2.46,
                "zone_temps_c": [650.0, 1285.0, 1310.0],
                "logical_seq": 1,
                "updated_ts": 1000,
            },
            {
                "event_id": "s3",
                "car_alias": "KC-003",
                "kiln_track": "TK-B",
                "slot_index": 3,
                "firing_zone": "soak_1310",
                "atmosphere": "reduction",
                "batts_spec": "Mullite-450x400x20",
                "load_weight_kg": 1200.0,
                "ware_density_g_cm3": 2.15,
                "zone_temps_c": [1310.0],
                "logical_seq": 1,
                "updated_ts": 1000,
            },
        ]
        ingested = KilnDeltaIngestor().ingest(events)
        idx = FiringZoneInvertedIndex(zone_weights={"firing_1280": 1.35, "soak_1310": 1.4})
        idx.build_segment(ingested.cars.values(), epoch=1, state_digest=ingested.state_digest)
        revoker = BattsSpallRevoker()
        retriever = CarSlotRetriever(idx, revoker, rrf_k=60)
        return idx, revoker, retriever

    def test_rrf_scale_invariance_across_heterogeneous_channels(self):
        _, _, retriever = self._setup_components()
        base_q = CarSearchQuery(
            query_zones=("firing_1280", "soak_1310"),
            atmosphere="reduction",
            target_density=2.42,
            query_ts=2000,
            top_k=5,
        )
        scaled_q = CarSearchQuery(
            query_zones=("firing_1280", "soak_1310"),
            atmosphere="reduction",
            target_density=2.42,
            query_ts=2000,
            top_k=5,
            zone_channel_scale=1.0,
            density_channel_scale=1000.0,
        )
        res_base = retriever.search(base_q)
        res_scaled = retriever.search(scaled_q)
        self.assertEqual(
            [c.car_id for c in res_base.candidates],
            [c.car_id for c in res_scaled.candidates],
        )
        self.assertEqual(
            [c.rrf_score for c in res_base.candidates],
            [c.rrf_score for c in res_scaled.candidates],
        )

    def test_half_open_revoke_window_filters_search_results(self):
        _, revoker, retriever = self._setup_components()
        revoker.register_revoke("rev-1", "KC-001", "sic_batts_spall", 1500, 2500, epoch=1)

        inside = retriever.search(
            CarSearchQuery(query_zones=("firing_1280",), target_density=2.42, query_ts=1500, top_k=5)
        )
        self.assertEqual(inside.filtered_revoked_cars, ("KC-001",))
        self.assertEqual([c.car_id for c in inside.candidates], ["KC-002"])

        boundary_end = retriever.search(
            CarSearchQuery(query_zones=("firing_1280",), target_density=2.42, query_ts=2500, top_k=5)
        )
        self.assertEqual(boundary_end.filtered_revoked_cars, ())
        self.assertIn("KC-001", [c.car_id for c in boundary_end.candidates])

    def test_density_compatibility_monotonic_with_distance(self):
        idx, _, _ = self._setup_components()
        seg = idx.get_segment()
        close_score = compute_density_compatibility(seg.car_profiles["KC-001"], target_density=2.42)
        far_score = compute_density_compatibility(seg.car_profiles["KC-003"], target_density=2.42)
        self.assertGreater(close_score, far_score)

    def test_max_load_and_batts_spec_constraints(self):
        _, _, retriever = self._setup_components()
        res = retriever.search(
            CarSearchQuery(
                query_zones=("firing_1280",),
                target_density=2.42,
                query_ts=2000,
                batts_spec="SiC-420x380x18",
                max_load_kg=1400.0,
            )
        )
        self.assertEqual([c.car_id for c in res.candidates], ["KC-001"])

    def test_cache_invalidation_clears_stale_search_results(self):
        _, _, retriever = self._setup_components()
        q = CarSearchQuery(query_zones=("firing_1280",), target_density=2.42, query_ts=2000)
        first = retriever.search(q)
        second = retriever.search(q)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        cleared = retriever.invalidate_cache()
        self.assertEqual(cleared, 1)
        third = retriever.search(q)
        self.assertFalse(third.cache_hit)

    def test_invalid_search_query_raises_error(self):
        with self.assertRaises(RetrieverQueryError):
            CarSearchQuery(query_zones=(), target_density=2.4, query_ts=100)
        with self.assertRaises(RetrieverQueryError):
            CarSearchQuery(query_zones=("firing_1280",), target_density=-1.0, query_ts=100)
        with self.assertRaises(RetrieverQueryError):
            CarSearchQuery(query_zones=("firing_1280",), target_density=2.4, query_ts=100, top_k=0)


if __name__ == "__main__":
    unittest.main()
