import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kiln_car_index.kiln_eval_harness import (
    STATUS_ALL_NEGATIVE_BUCKET,
    STATUS_EMPTY_HIT_POOL,
    STATUS_EMPTY_RELEVANT_SET,
    STATUS_OK,
    EvalHarnessError,
    KilnEvalHarness,
    compute_mrr,
    compute_ndcg_at_k,
    compute_recall_at_k,
)


class TestKilnEvalHarness(unittest.TestCase):
    def test_empty_hit_pool_and_relevant_set_safe_handling(self):
        harness = KilnEvalHarness(default_k=3)
        report = harness.evaluate(
            [
                {"query_id": "q-empty-hits", "retrieved_ids": [], "relevant_ids": ["KC-001"], "bucket": "b1"},
                {"query_id": "q-empty-rel", "retrieved_ids": ["KC-001"], "relevant_ids": [], "bucket": "b2"},
            ]
        )
        self.assertEqual(report.empty_hit_pool_count, 1)
        self.assertEqual(report.empty_relevant_set_count, 1)
        self.assertEqual(report.mean_recall_at_k, 0.0)
        self.assertEqual(report.mean_mrr, 0.0)
        self.assertEqual(report.mean_ndcg_at_k, 0.0)
        self.assertEqual(report.case_outcomes[0].status, STATUS_EMPTY_HIT_POOL)
        self.assertEqual(report.case_outcomes[1].status, STATUS_EMPTY_RELEVANT_SET)

    def test_all_negative_bucket_counted_explicitly(self):
        harness = KilnEvalHarness(default_k=3)
        report = harness.evaluate(
            [
                {
                    "query_id": "q-neg",
                    "retrieved_ids": ["KC-002", "KC-003", "KC-004"],
                    "relevant_ids": ["KC-009"],
                    "bucket": "neg_bucket",
                }
            ]
        )
        self.assertEqual(report.all_negative_bucket_count, 1)
        self.assertEqual(report.case_outcomes[0].status, STATUS_ALL_NEGATIVE_BUCKET)
        self.assertEqual(report.mean_ndcg_at_k, 0.0)

    def test_perfect_ranking_metrics_equal_one(self):
        harness = KilnEvalHarness(default_k=2)
        report = harness.evaluate(
            [
                {
                    "query_id": "q-perf",
                    "retrieved_ids": ["KC-001", "KC-002", "KC-003"],
                    "relevant_ids": ["KC-001", "KC-002"],
                }
            ]
        )
        self.assertEqual(report.case_outcomes[0].status, STATUS_OK)
        self.assertAlmostEqual(report.mean_recall_at_k, 1.0, places=6)
        self.assertAlmostEqual(report.mean_mrr, 1.0, places=6)
        self.assertAlmostEqual(report.mean_ndcg_at_k, 1.0, places=6)

    def test_partial_recall_mrr_ndcg_exact_values(self):
        recall = compute_recall_at_k(["KC-003", "KC-001", "KC-004"], ["KC-001", "KC-002"], k=3)
        mrr = compute_mrr(["KC-003", "KC-001", "KC-004"], ["KC-001", "KC-002"], k=3)
        ndcg = compute_ndcg_at_k(["KC-003", "KC-001", "KC-004"], ["KC-001", "KC-002"], k=3)
        self.assertAlmostEqual(recall, 0.5, places=6)
        self.assertAlmostEqual(mrr, 0.5, places=6)
        self.assertGreater(ndcg, 0.0)
        self.assertLess(ndcg, 1.0)

    def test_bucket_breakdown_aggregation(self):
        harness = KilnEvalHarness(default_k=3)
        report = harness.evaluate(
            [
                {"query_id": "q1", "retrieved_ids": ["KC-001"], "relevant_ids": ["KC-001"], "bucket": "reduction"},
                {"query_id": "q2", "retrieved_ids": [], "relevant_ids": ["KC-002"], "bucket": "empty"},
            ]
        )
        self.assertEqual(report.bucket_breakdown["reduction"]["mean_recall_at_k"], 1.0)
        self.assertEqual(report.bucket_breakdown["empty"]["mean_recall_at_k"], 0.0)

    def test_invalid_k_or_case_rejected(self):
        with self.assertRaises(EvalHarnessError):
            KilnEvalHarness(default_k=0)
        harness = KilnEvalHarness(default_k=3)
        with self.assertRaises(EvalHarnessError):
            harness.evaluate([{"query_id": "", "retrieved_ids": [], "relevant_ids": []}])


if __name__ == "__main__":
    unittest.main()
