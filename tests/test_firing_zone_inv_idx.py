import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.firing_zone_inv_idx import (
    FiringZoneIndexError,
    FiringZoneInvertedIndex,
    compute_config_hash,
)
from kiln_car_index.kiln_delta_ingestor import KilnDeltaIngestor


class TestFiringZoneInvIdx(unittest.TestCase):
    def _build_cars(self):
        events = [
            {
                "event_id": "c1",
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
                "op": "upsert",
            },
            {
                "event_id": "c2",
                "car_alias": "KC-002",
                "kiln_track": "TK-A",
                "slot_index": 2,
                "firing_zone": "oxidize_1050",
                "atmosphere": "oxidation",
                "batts_spec": "Mullite-450x400x20",
                "load_weight_kg": 1150.0,
                "ware_density_g_cm3": 2.25,
                "zone_temps_c": [640.0, 1050.0],
                "logical_seq": 1,
                "updated_ts": 1000,
                "op": "upsert",
            },
            {
                "event_id": "c3",
                "car_alias": "KC-003",
                "kiln_track": "TK-B",
                "slot_index": 3,
                "firing_zone": "firing_1280",
                "atmosphere": "reduction",
                "batts_spec": "SiC-420x380x18",
                "load_weight_kg": 1400.0,
                "ware_density_g_cm3": 2.45,
                "zone_temps_c": [1280.0],
                "logical_seq": 1,
                "updated_ts": 1000,
                "op": "retire",
            },
        ]
        return KilnDeltaIngestor().ingest(events)

    def test_build_segment_and_zone_postings(self):
        report = self._build_cars()
        idx = FiringZoneInvertedIndex(zone_weights={"firing_1280": 1.35})
        seg = idx.build_segment(report.cars.values(), epoch=1, state_digest=report.state_digest)
        self.assertEqual(seg.epoch, 1)
        self.assertEqual(seg.zone_postings["firing_1280"], ("KC-001",))
        self.assertEqual(seg.zone_postings["oxidize_1050"], ("KC-002",))

    def test_config_hash_isolates_generation_views(self):
        report = self._build_cars()
        idx = FiringZoneInvertedIndex(zone_weights={"firing_1280": 1.35})
        seg1 = idx.build_segment(report.cars.values(), epoch=1, state_digest="d1", activate=True)
        seg2 = idx.build_segment(report.cars.values(), epoch=2, state_digest="d2", activate=False)
        self.assertNotEqual(seg1.config_hash, seg2.config_hash)
        self.assertEqual(idx.active_config_hash, seg1.config_hash)
        idx.activate_config(seg2.config_hash)
        self.assertEqual(idx.get_segment().epoch, 2)

    def test_atmosphere_and_batts_filter_postings(self):
        report = self._build_cars()
        idx = FiringZoneInvertedIndex()
        idx.build_segment(report.cars.values(), epoch=1, state_digest=report.state_digest)
        hits = idx.query_candidates(["firing_1280"], atmosphere="reduction", batts_spec="SiC-420x380x18")
        self.assertEqual(list(hits.keys()), ["KC-001"])
        empty_hits = idx.query_candidates(["firing_1280"], atmosphere="oxidation")
        self.assertEqual(empty_hits, {})

    def test_query_cache_hit_and_invalidation(self):
        report = self._build_cars()
        idx = FiringZoneInvertedIndex()
        seg = idx.build_segment(report.cars.values(), epoch=1, state_digest="d1")
        idx.query_candidates(["firing_1280"])
        idx.query_candidates(["firing_1280"])
        self.assertEqual(idx.stats().cache_hits, 1)
        self.assertEqual(idx.stats().cache_misses, 1)
        removed = idx.invalidate_cache(retain_hash=seg.config_hash)
        self.assertGreaterEqual(removed, 1)
        idx.query_candidates(["firing_1280"])
        self.assertEqual(idx.stats().cache_misses, 2)

    def test_retired_car_excluded_from_segment(self):
        report = self._build_cars()
        idx = FiringZoneInvertedIndex()
        seg = idx.build_segment(report.cars.values(), epoch=1, state_digest=report.state_digest)
        self.assertNotIn("KC-003", seg.car_profiles)

    def test_empty_query_zones_or_bad_hash_rejected(self):
        h1 = compute_config_hash(1, "v1", {"firing_1280": 1.0}, "abc")
        h2 = compute_config_hash(2, "v1", {"firing_1280": 1.0}, "abc")
        self.assertNotEqual(h1, h2)
        idx = FiringZoneInvertedIndex()
        with self.assertRaises(FiringZoneIndexError):
            idx.get_segment("missing")
        report = self._build_cars()
        idx.build_segment(report.cars.values(), epoch=1, state_digest="abc")
        with self.assertRaises(FiringZoneIndexError):
            idx.query_candidates([])


if __name__ == "__main__":
    unittest.main()
