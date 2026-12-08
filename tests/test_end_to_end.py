import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.cli import main as cli_main
from kiln_car_index.cli import run_degraded, run_demo
from kiln_car_index.kiln_orchestrator import KilnCarOrchestrator
from kiln_car_index.server import create_server


def _http_json(url: str, method: str = "GET", payload: dict | None = None, raw_body: bytes | None = None):
    data = raw_body
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif raw_body is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, method=method, headers=headers)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class TestEndToEnd(unittest.TestCase):
    def test_cli_demo_and_degraded_modes(self):
        demo_out = run_demo()
        self.assertEqual(demo_out["mode"], "demo")
        self.assertTrue(demo_out["audit_chain_valid"])
        self.assertEqual(demo_out["epoch_state"]["current_epoch"], 2)
        self.assertIn("KC-002", demo_out["search_result"]["filtered_revoked_cars"])

        deg_out = run_degraded()
        self.assertEqual(deg_out["mode"], "degraded")
        self.assertTrue(deg_out["stale_epoch_rejected"])
        self.assertLess(deg_out["logsumexp_abs_err_vs_decimal"], 1e-6)
        self.assertLess(deg_out["batch_invariance_abs_diff"], 1e-6)
        self.assertTrue(deg_out["audit_chain_valid"])

    def test_cli_publish_search_rollback_subcommands(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli.sqlite"
            sample_events = Path(__file__).resolve().parents[1] / "sample_data" / "kiln_delta_events.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc1 = cli_main(["--db-path", str(db_path), "publish", "--events", str(sample_events), "--expected-epoch", "1"])
                rc2 = cli_main(
                    [
                        "--db-path",
                        str(db_path),
                        "search",
                        "--zone",
                        "firing_1280",
                        "--atmosphere",
                        "reduction",
                        "--density",
                        "2.43",
                        "--ts",
                        "1735695000",
                    ]
                )
                rc3 = cli_main(
                    [
                        "--db-path",
                        str(db_path),
                        "rollback",
                        "--expected-epoch",
                        "2",
                        "--target-epoch",
                        "1",
                        "--reason",
                        "spall",
                    ]
                )
            self.assertEqual((rc1, rc2, rc3), (0, 0, 0))

    def test_http_api_full_lifecycle_and_400_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            orch = KilnCarOrchestrator(
                db_path=Path(tmp) / "http.sqlite",
                audit_export_path=Path(tmp) / "audit_export.json",
            )
            httpd, _ = create_server(host="127.0.0.1", port=0, orchestrator=orch)
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                st, health = _http_json(f"{base}/healthz")
                self.assertEqual(st, 200)
                self.assertEqual(health["status"], "ok")

                st, routes = _http_json(f"{base}/routes")
                self.assertEqual(st, 200)
                self.assertGreaterEqual(len(routes["routes"]), 10)

                sample_dir = Path(__file__).resolve().parents[1] / "sample_data"
                events = json.loads((sample_dir / "kiln_delta_events.json").read_text(encoding="utf-8"))

                st, ing = _http_json(f"{base}/api/kiln/ingest", "POST", {"events": events})
                self.assertEqual(st, 200)
                self.assertEqual(ing["ingested_events"], len(events))

                st, pub = _http_json(f"{base}/api/kiln/publish", "POST", {"expected_epoch": 1, "note": "http_pub"})
                self.assertEqual(st, 200)
                self.assertEqual(pub["new_epoch"], 2)

                st, rev = _http_json(
                    f"{base}/api/kiln/revoke",
                    "POST",
                    {
                        "revoke_id": "rev-http-1",
                        "car_id": "窑车02号",
                        "reason": "sic_batts_spall",
                        "start_ts": 1735694000,
                        "end_ts": 1735697000,
                    },
                )
                self.assertEqual(st, 200)
                self.assertEqual(rev["revoke"]["car_id"], "KC-002")

                st, srch = _http_json(
                    f"{base}/api/kiln/search",
                    "POST",
                    {
                        "query_zones": ["firing_1280", "soak_1310"],
                        "atmosphere": "reduction",
                        "target_density": 2.43,
                        "query_ts": 1735695000,
                        "top_k": 5,
                    },
                )
                self.assertEqual(st, 200)
                self.assertIn("KC-002", srch["filtered_revoked_cars"])
                self.assertTrue(len(srch["ranked_cars"]) >= 1)

                st, state = _http_json(f"{base}/api/epoch/state")
                self.assertEqual(st, 200)
                self.assertEqual(state["current_epoch"], 2)

                st, ev_res = _http_json(
                    f"{base}/api/eval/harness",
                    "POST",
                    {
                        "k": 3,
                        "cases": [
                            {"query_id": "q1", "retrieved_ids": ["KC-001"], "relevant_ids": ["KC-001"]},
                            {"query_id": "q2", "retrieved_ids": [], "relevant_ids": ["KC-005"]},
                        ],
                    },
                )
                self.assertEqual(st, 200)
                self.assertEqual(ev_res["empty_hit_pool_count"], 1)

                st, rb = _http_json(
                    f"{base}/api/kiln/rollback",
                    "POST",
                    {"expected_epoch": 2, "target_epoch": 1, "reason": "batts_spall"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(rb["new_epoch"], 3)

                st, chain = _http_json(f"{base}/api/audit/chain")
                self.assertEqual(st, 200)
                self.assertTrue(chain["verify"]["valid"])

                # Invalid requests must return HTTP 400 JSON
                st, bad_json = _http_json(f"{base}/api/kiln/search", "POST", raw_body=b"{not-json")
                self.assertEqual(st, 400)
                self.assertIn("error", bad_json)

                st, bad_win = _http_json(
                    f"{base}/api/kiln/revoke",
                    "POST",
                    {
                        "revoke_id": "bad",
                        "car_id": "KC-001",
                        "reason": "spall",
                        "start_ts": 2000,
                        "end_ts": 2000,
                    },
                )
                self.assertEqual(st, 400)
                self.assertIn("error", bad_win)

                st, stale_pub = _http_json(
                    f"{base}/api/kiln/publish",
                    "POST",
                    {"expected_epoch": 1, "events": events},
                )
                self.assertEqual(st, 400)
                self.assertEqual(stale_pub["error"], "StaleEpochError")
            finally:
                httpd.shutdown()
                httpd.server_close()
                orch.close()


if __name__ == "__main__":
    unittest.main()
