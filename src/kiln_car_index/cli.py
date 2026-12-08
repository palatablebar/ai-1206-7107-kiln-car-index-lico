from __future__ import annotations

import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

from kiln_car_index.car_gen_controller.contracts import StaleEpochError
from kiln_car_index.kiln_orchestrator import KilnCarOrchestrator
from kiln_car_index.kiln_yield_ranker.contracts import CarYieldInput
from kiln_car_index.kiln_yield_ranker.service import (
    KilnYieldRanker,
    pad_temperature_batch,
    stable_logsumexp,
    stable_softmax,
)


def _sample_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "sample_data"


def _load_sample_json(name: str) -> Any:
    with open(_sample_dir() / name, "r", encoding="utf-8") as handle:
        return json.load(handle)


def run_demo(db_path: str | None = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_file = Path(db_path) if db_path else (Path(tmp_dir) / "demo_epoch.sqlite")
        export_file = Path(tmp_dir) / "demo_audit.json"
        orch = KilnCarOrchestrator(db_path=db_file, audit_export_path=export_file)
        try:
            events = _load_sample_json("kiln_delta_events.json")
            revokes = _load_sample_json("batts_spall_revokes.json")
            eval_payload = _load_sample_json("kiln_eval_queries.json")

            ingest_summary = orch.ingest_delta_events(events)
            pub_receipt = orch.publish_events(expected_epoch=1, note="sample_delta_publish")
            revoke_receipts = [orch.register_batts_revoke(item) for item in revokes]

            search_result = orch.search_cars(
                {
                    "query_zones": ["firing_1280", "soak_1310"],
                    "atmosphere": "reduction",
                    "target_density": 2.44,
                    "query_ts": 1735695000,
                    "top_k": 5,
                }
            )
            eval_result = orch.evaluate_harness(
                eval_payload["cases"], k=int(eval_payload.get("k", 3))
            )
            audit_result = orch.get_audit_chain()
            return {
                "mode": "demo",
                "epoch_state": orch.get_epoch_state(),
                "ingest_summary": ingest_summary,
                "publish_receipt": pub_receipt,
                "revoke_count": len(revoke_receipts),
                "search_result": search_result,
                "eval_summary": {
                    "total_cases": eval_result["total_cases"],
                    "mean_recall_at_k": eval_result["mean_recall_at_k"],
                    "mean_mrr": eval_result["mean_mrr"],
                    "mean_ndcg_at_k": eval_result["mean_ndcg_at_k"],
                    "empty_hit_pool_count": eval_result["empty_hit_pool_count"],
                    "all_negative_bucket_count": eval_result["all_negative_bucket_count"],
                },
                "audit_chain_valid": audit_result["verify"]["valid"],
            }
        finally:
            orch.close()


def run_degraded(db_path: str | None = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_file = Path(db_path) if db_path else (Path(tmp_dir) / "degraded_epoch.sqlite")
        orch = KilnCarOrchestrator(db_path=db_file)
        try:
            events = _load_sample_json("kiln_delta_events.json")
            orch.publish_events(expected_epoch=1, raw_events=events, note="pre_spall")
            stale_rejected = False
            try:
                orch.publish_events(expected_epoch=1, raw_events=events, note="stale_writer")
            except StaleEpochError:
                stale_rejected = True

            extreme_logits = [500.0, -500.0, 499.5]
            probs = stable_softmax(extreme_logits)
            lse = stable_logsumexp(extreme_logits)
            dec_exps = [Decimal(str(x)).exp() for x in extreme_logits]
            dec_lse = float(sum(dec_exps).ln())

            ranker = KilnYieldRanker()
            short_item = CarYieldInput("KC-001", 0.032, (648.0, 1280.0, 420.0), 2.42, 1350.0)
            long_item = CarYieldInput("KC-002", 0.030, (650.0, 1050.0, 1280.0, 1310.0, 418.0), 2.46, 1480.0)
            single_res = ranker.score_single(short_item)
            padded_batch = pad_temperature_batch([short_item, long_item], pad_value=-999.0)
            batch_res = ranker.score_batch(padded_batch)
            batch_diff = abs(single_res.yield_probability - batch_res[0].yield_probability)

            rollback_receipt = orch.rollback_epoch(
                expected_epoch=2,
                target_epoch=1,
                reason="emergency_batts_spall_degraded",
            )
            degraded_eval = orch.evaluate_harness(
                [
                    {"query_id": "empty-hits", "retrieved_ids": [], "relevant_ids": ["KC-001"]},
                    {"query_id": "empty-rel", "retrieved_ids": ["KC-001"], "relevant_ids": []},
                    {"query_id": "all-neg", "retrieved_ids": ["KC-004"], "relevant_ids": ["KC-009"]},
                ],
                k=3,
            )
            return {
                "mode": "degraded",
                "stale_epoch_rejected": stale_rejected,
                "extreme_logits_sum": round(sum(probs), 12),
                "logsumexp_abs_err_vs_decimal": abs(lse - dec_lse),
                "batch_invariance_abs_diff": batch_diff,
                "rollback_receipt": rollback_receipt,
                "degraded_eval": degraded_eval,
                "audit_chain_valid": orch.get_audit_chain()["verify"]["valid"],
            }
        finally:
            orch.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kiln_car_index", description="Kiln car schedule index CLI")
    parser.add_argument("--db-path", default=None, help="Optional SQLite WAL database path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run full sample workflow")
    sub.add_parser("degraded", help="Run degraded fault-handling verification")

    pub_p = sub.add_parser("publish", help="Publish delta events into a new generation")
    pub_p.add_argument("--events", required=True, help="Path to delta events JSON file")
    pub_p.add_argument("--expected-epoch", type=int, default=None, help="Optimistic expected epoch")
    pub_p.add_argument("--note", default="cli_publish", help="Publish note")

    rb_p = sub.add_parser("rollback", help="Rollback active generation to target epoch")
    rb_p.add_argument("--expected-epoch", type=int, required=True)
    rb_p.add_argument("--target-epoch", type=int, required=True)
    rb_p.add_argument("--reason", default="batts_spall_rollback")

    sr_p = sub.add_parser("search", help="Search eligible kiln cars with RRF and yield ranking")
    sr_p.add_argument("--zone", action="append", required=True, help="Firing zone token")
    sr_p.add_argument("--atmosphere", default=None)
    sr_p.add_argument("--batts-spec", default=None)
    sr_p.add_argument("--density", type=float, required=True)
    sr_p.add_argument("--ts", type=int, required=True)
    sr_p.add_argument("--top-k", type=int, default=5)

    args = parser.parse_args(argv)
    if args.command == "demo":
        print(json.dumps(run_demo(args.db_path), ensure_ascii=False, indent=2))
        return 0
    if args.command == "degraded":
        print(json.dumps(run_degraded(args.db_path), ensure_ascii=False, indent=2))
        return 0

    orch = KilnCarOrchestrator(db_path=args.db_path)
    try:
        if args.command == "publish":
            with open(args.events, "r", encoding="utf-8") as handle:
                raw_events = json.load(handle)
            exp = (
                args.expected_epoch
                if args.expected_epoch is not None
                else orch.get_epoch_state()["current_epoch"]
            )
            out = orch.publish_events(expected_epoch=exp, raw_events=raw_events, note=args.note)
        elif args.command == "rollback":
            out = orch.rollback_epoch(
                expected_epoch=args.expected_epoch,
                target_epoch=args.target_epoch,
                reason=args.reason,
            )
        elif args.command == "search":
            out = orch.search_cars(
                {
                    "query_zones": args.zone,
                    "atmosphere": args.atmosphere,
                    "batts_spec": args.batts_spec,
                    "target_density": args.density,
                    "query_ts": args.ts,
                    "top_k": args.top_k,
                }
            )
        else:
            parser.error(f"Unknown command {args.command}")
            return 2
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    finally:
        orch.close()


if __name__ == "__main__":
    sys.exit(main())
