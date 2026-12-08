import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.batts_spall_revoker import (
    BattsSpallRevoker,
    HalfOpenIntervalError,
    merge_half_open_windows,
)


class TestBattsSpallRevoker(unittest.TestCase):
    def test_half_open_boundary_no_overlap_or_gap(self):
        revoker = BattsSpallRevoker()
        revoker.register_revoke("r1", "KC-001", "sic_batts_spall", 1000, 2000, epoch=1)
        revoker.register_revoke("r2", "KC-001", "lining_repair", 2000, 3500, epoch=1)

        self.assertFalse(revoker.is_blocked("KC-001", 999))
        check_1000 = revoker.check_car("KC-001", 1000)
        self.assertTrue(check_1000.blocked)
        self.assertEqual([r.revoke_id for r in check_1000.matched_revokes], ["r1"])

        check_2000 = revoker.check_car("KC-001", 2000)
        self.assertTrue(check_2000.blocked)
        self.assertEqual([r.revoke_id for r in check_2000.matched_revokes], ["r2"])

        self.assertFalse(revoker.is_blocked("KC-001", 3500))

    def test_rejects_degenerate_or_inverted_interval(self):
        revoker = BattsSpallRevoker()
        with self.assertRaises(HalfOpenIntervalError):
            revoker.register_revoke("bad-eq", "KC-001", "spall", 2000, 2000)
        with self.assertRaises(HalfOpenIntervalError):
            revoker.register_revoke("bad-inv", "KC-001", "spall", 2500, 2000)
        with self.assertRaises(HalfOpenIntervalError):
            revoker.register_revoke("bad-neg", "KC-001", "spall", -5, 100)

    def test_adjacent_windows_merge_exact_duration(self):
        merged = merge_half_open_windows([(100, 200), (200, 350), (300, 450), (600, 700)])
        self.assertEqual(merged, [(100, 450), (600, 700)])

        revoker = BattsSpallRevoker()
        revoker.register_revoke("w1", "KC-002", "spall", 100, 200, epoch=1)
        revoker.register_revoke("w2", "KC-002", "repair", 200, 350, epoch=1)
        self.assertEqual(revoker.merged_windows("KC-002"), [(100, 350)])
        self.assertEqual(revoker.total_blocked_duration("KC-002"), 250)

    def test_alias_resolution_blocks_all_car_aliases(self):
        aliases = {"窑车02号": "KC-002", "car_002": "KC-002", "KC-002": "KC-002"}
        revoker = BattsSpallRevoker(alias_resolver=lambda x: aliases.get(x, x))
        revoker.register_revoke("r-alias", "窑车02号", "spall", 500, 900, epoch=1)
        self.assertTrue(revoker.is_blocked("car_002", 700))
        self.assertTrue(revoker.is_blocked("KC-002", 500))
        self.assertFalse(revoker.is_blocked("car_002", 900))

    def test_rollback_above_epoch_drops_future_revokes(self):
        revoker = BattsSpallRevoker()
        revoker.register_revoke("e1", "KC-001", "spall", 100, 300, epoch=1)
        revoker.register_revoke("e2", "KC-001", "spall", 400, 600, epoch=2)
        revoker.register_revoke("e3", "KC-004", "spall", 700, 900, epoch=3)
        removed = revoker.rollback_above_epoch(1)
        self.assertEqual(removed, ["e2", "e3"])
        self.assertTrue(revoker.is_blocked("KC-001", 200))
        self.assertFalse(revoker.is_blocked("KC-001", 500))
        self.assertFalse(revoker.is_blocked("KC-004", 800))

    def test_snapshot_and_restore_roundtrip(self):
        revoker = BattsSpallRevoker()
        revoker.register_revoke("s1", "KC-005", "spall", 10, 50, epoch=2, severity="major")
        snap = revoker.snapshot_records()
        restored = BattsSpallRevoker()
        count = restored.restore_records(snap)
        self.assertEqual(count, 1)
        self.assertTrue(restored.is_blocked("KC-005", 25))


if __name__ == "__main__":
    unittest.main()
