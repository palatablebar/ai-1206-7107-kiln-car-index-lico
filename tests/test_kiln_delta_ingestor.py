import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.kiln_delta_ingestor import (
    KilnDeltaError,
    KilnDeltaIngestor,
    normalize_alias_token,
)


class TestKilnDeltaIngestor(unittest.TestCase):
    def _sample_events(self):
        return [
            {
                "event_id": "e-1",
                "car_alias": "窑车12号",
                "alias_group": ["KC-012", "car_12", "窑车12号"],
                "kiln_track": "TK-A",
                "slot_index": 12,
                "firing_zone": "preheat_650",
                "atmosphere": "oxidation",
                "batts_spec": "SiC-420x380x18",
                "load_weight_kg": 1200.0,
                "ware_density_g_cm3": 2.38,
                "zone_temps_c": [645.0, 1020.0],
                "logical_seq": 1,
                "updated_ts": 1735690000,
                "op": "upsert",
            },
            {
                "event_id": "e-2",
                "car_alias": "car_12",
                "alias_group": ["KC-012", "TC-A12"],
                "kiln_track": "TK-A",
                "slot_index": 12,
                "firing_zone": "firing_1280",
                "atmosphere": "reduction",
                "batts_spec": "SiC-420x380x18",
                "load_weight_kg": 1360.0,
                "ware_density_g_cm3": 2.44,
                "zone_temps_c": [650.0, 1050.0, 1282.0],
                "logical_seq": 3,
                "updated_ts": 1735690120,
                "op": "upsert",
            },
            {
                "event_id": "e-3",
                "car_alias": "KC-012",
                "kiln_track": "TK-A",
                "slot_index": 12,
                "firing_zone": "oxidize_1050",
                "atmosphere": "oxidation",
                "batts_spec": "SiC-420x380x18",
                "load_weight_kg": 1280.0,
                "ware_density_g_cm3": 2.40,
                "zone_temps_c": [648.0, 1052.0],
                "logical_seq": 2,
                "updated_ts": 1735690060,
                "op": "upsert",
            },
        ]

    def test_permutation_invariant_out_of_order_merge(self):
        events = self._sample_events()
        baseline = KilnDeltaIngestor().ingest(events)
        rng = random.Random(7107)
        for _ in range(10):
            shuffled = list(events)
            rng.shuffle(shuffled)
            report = KilnDeltaIngestor().ingest(shuffled)
            self.assertEqual(report.state_digest, baseline.state_digest)
            self.assertEqual(report.cars["KC-012"], baseline.cars["KC-012"])

    def test_multi_alias_equivalence_class_merging(self):
        ingestor = KilnDeltaIngestor(alias_clusters=[["KC-009", "窑车09号", "car_009"]])
        report = ingestor.ingest(
            [
                {
                    "event_id": "a-1",
                    "car_alias": "窑车09号",
                    "kiln_track": "TK-B",
                    "slot_index": 9,
                    "firing_zone": "soak_1310",
                    "atmosphere": "reduction",
                    "batts_spec": "Mullite-450x400x20",
                    "load_weight_kg": 1400.0,
                    "ware_density_g_cm3": 2.47,
                    "zone_temps_c": [1310.0],
                    "logical_seq": 1,
                    "updated_ts": 1735691000,
                },
                {
                    "event_id": "a-2",
                    "car_alias": "car_009",
                    "alias_group": ["TC-B09"],
                    "kiln_track": "TK-B",
                    "slot_index": 9,
                    "firing_zone": "cool_420",
                    "atmosphere": "neutral",
                    "batts_spec": "Mullite-450x400x20",
                    "load_weight_kg": 1390.0,
                    "ware_density_g_cm3": 2.46,
                    "zone_temps_c": [420.0],
                    "logical_seq": 2,
                    "updated_ts": 1735691100,
                },
            ]
        )
        self.assertEqual(report.canonical_car_count, 1)
        self.assertIn("KC-009", report.cars)
        self.assertEqual(ingestor.resolve_car_id("TC-B09"), "KC-009")
        self.assertEqual(report.cars["KC-009"].zone_history, ("cool_420", "soak_1310"))

    def test_retire_event_and_latest_seq_wins(self):
        events = self._sample_events()
        events.append(
            {
                "event_id": "e-4",
                "car_alias": "TC-A12",
                "kiln_track": "TK-A",
                "slot_index": 12,
                "firing_zone": "cool_420",
                "atmosphere": "neutral",
                "batts_spec": "SiC-420x380x18",
                "load_weight_kg": 1360.0,
                "ware_density_g_cm3": 2.44,
                "zone_temps_c": [410.0],
                "logical_seq": 4,
                "updated_ts": 1735690200,
                "op": "retire",
            }
        )
        report = KilnDeltaIngestor().ingest(events)
        self.assertFalse(report.cars["KC-012"].active)
        self.assertEqual(report.retired_car_count, 1)
        self.assertEqual(report.active_car_count, 0)

    def test_unicode_whitespace_alias_normalization(self):
        self.assertEqual(normalize_alias_token("  ＫＣ－０１２ "), "KC-012")
        with self.assertRaises(KilnDeltaError):
            normalize_alias_token("   ")

    def test_invalid_delta_payload_rejected(self):
        ingestor = KilnDeltaIngestor()
        with self.assertRaises(KilnDeltaError):
            ingestor.parse_events(
                [
                    {
                        "event_id": "bad-1",
                        "car_alias": "KC-099",
                        "kiln_track": "TK-A",
                        "slot_index": 0,
                        "firing_zone": "firing_1280",
                        "atmosphere": "plasma",
                        "batts_spec": "SiC",
                        "load_weight_kg": -10.0,
                        "ware_density_g_cm3": 2.4,
                        "zone_temps_c": [1280.0],
                        "logical_seq": 1,
                        "updated_ts": 100,
                    }
                ]
            )

    def test_incremental_merge_on_base_cars(self):
        ingestor = KilnDeltaIngestor()
        first = ingestor.ingest(self._sample_events()[:1])
        second = ingestor.ingest(self._sample_events()[1:], base_cars=first.cars)
        self.assertEqual(second.cars["KC-012"].logical_seq, 3)
        self.assertEqual(second.cars["KC-012"].firing_zone, "firing_1280")


if __name__ == "__main__":
    unittest.main()
