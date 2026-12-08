import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.tunnel_audit_store import (
    GENESIS_HASH,
    AuditLedgerEntry,
    AuditStoreError,
    TunnelAuditStore,
)


class TestTunnelAuditStore(unittest.TestCase):
    def test_sha256_hash_chain_detects_single_byte_tampering(self):
        store = TunnelAuditStore()
        store.append_event("generation_publish", epoch=1, config_hash="cfg-1", summary={"cars": 4})
        store.append_event("batts_spall_revoke", epoch=1, config_hash="cfg-1", summary={"car": "KC-002"})
        self.assertTrue(store.verify_chain().valid)

        entries = store.list_entries()
        tampered = AuditLedgerEntry(
            seq=entries[0].seq,
            event_type=entries[0].event_type,
            epoch=entries[0].epoch,
            config_hash=entries[0].config_hash,
            payload_digest=entries[0].payload_digest,
            prev_hash=entries[0].prev_hash,
            entry_hash=entries[0].entry_hash,
            created_ts=entries[0].created_ts,
            summary={"cars": 5},
        )
        store.load_entries([tampered, entries[1]])
        verify = store.verify_chain()
        self.assertFalse(verify.valid)
        self.assertEqual(verify.broken_seq, 1)

    def test_atomic_json_export_fsync_replace(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TunnelAuditStore()
            store.append_event("generation_publish", epoch=1, config_hash="cfg-a", summary={"ok": True})
            export_path = Path(tmp) / "nested" / "audit_out.json"
            meta = store.export_atomic_json(export_path)
            self.assertTrue(export_path.is_file())
            self.assertTrue(meta["chain_valid"])
            loaded = json.loads(export_path.read_text(encoding="utf-8"))
            self.assertEqual(len(loaded["entries"]), 1)
            self.assertTrue(loaded["chain_verify"]["valid"])

    def test_config_hash_bound_summary_cache_invalidation(self):
        store = TunnelAuditStore()
        store.append_event("generation_publish", epoch=1, config_hash="cfg-1", summary={"step": 1})
        v1 = store.cached_view("cfg-1")
        v2 = store.cached_view("cfg-1")
        self.assertFalse(v1["cache_hit"])
        self.assertTrue(v2["cache_hit"])

        cleared = store.invalidate_cache(retain_config_hash="cfg-2")
        self.assertEqual(cleared, 1)
        v3 = store.cached_view("cfg-1")
        self.assertFalse(v3["cache_hit"])

    def test_load_and_verify_multiple_entries(self):
        store = TunnelAuditStore()
        for i in range(1, 5):
            store.append_event("publish", epoch=i, config_hash=f"cfg-{i}", summary={"i": i}, created_ts=100 + i)
        serialized = [e.to_dict() for e in store.list_entries()]
        reloaded = TunnelAuditStore()
        reloaded.load_entries(serialized)
        res = reloaded.verify_chain()
        self.assertTrue(res.valid)
        self.assertEqual(res.total_entries, 4)

    def test_empty_chain_verifies_at_genesis(self):
        store = TunnelAuditStore()
        res = store.verify_chain()
        self.assertTrue(res.valid)
        self.assertEqual(res.head_hash, GENESIS_HASH)
        self.assertEqual(res.total_entries, 0)

    def test_invalid_audit_inputs_rejected(self):
        store = TunnelAuditStore()
        with self.assertRaises(AuditStoreError):
            store.append_event("", epoch=1, config_hash="cfg-1")
        with self.assertRaises(AuditStoreError):
            store.append_event("publish", epoch=-1, config_hash="cfg-1")
        with self.assertRaises(AuditStoreError):
            store.append_event("publish", epoch=1, config_hash="")


if __name__ == "__main__":
    unittest.main()
