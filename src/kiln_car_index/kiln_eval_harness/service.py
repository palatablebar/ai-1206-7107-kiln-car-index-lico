from __future__ import annotations

import math
from typing import Iterable, Sequence

from kiln_car_index.kiln_eval_harness.contracts import (
    STATUS_ALL_NEGATIVE_BUCKET,
    STATUS_EMPTY_HIT_POOL,
    STATUS_EMPTY_RELEVANT_SET,
    STATUS_OK,
    EvalCaseOutcome,
    EvalHarnessError,
    EvalQueryCase,
    EvalSummaryReport,
)


def _dedup_ordered(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def compute_recall_at_k(retrieved: Sequence[str], relevant: Sequence[str], k: int) -> float:
    if k < 1:
        raise EvalHarnessError("k must be >= 1")
    rel_set = set(relevant)
    if not rel_set or not retrieved:
        return 0.0
    top_k = _dedup_ordered(retrieved)[:k]
    hits = sum(1 for cid in top_k if cid in rel_set)
    return hits / len(rel_set)


def compute_mrr(retrieved: Sequence[str], relevant: Sequence[str], k: int | None = None) -> float:
    rel_set = set(relevant)
    if not rel_set or not retrieved:
        return 0.0
    ordered = _dedup_ordered(retrieved)
    window = ordered[:k] if k is not None else ordered
    for rank, cid in enumerate(window, start=1):
        if cid in rel_set:
            return 1.0 / rank
    return 0.0


def compute_ndcg_at_k(retrieved: Sequence[str], relevant: Sequence[str], k: int) -> float:
    if k < 1:
        raise EvalHarnessError("k must be >= 1")
    rel_set = set(relevant)
    if not rel_set or not retrieved:
        return 0.0
    top_k = _dedup_ordered(retrieved)[:k]
    dcg = 0.0
    for rank, cid in enumerate(top_k, start=1):
        if cid in rel_set:
            dcg += 1.0 / math.log2(rank + 1)
    ideal_hits = min(len(rel_set), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    if idcg <= 0.0:
        return 0.0
    return dcg / idcg


class KilnEvalHarness:
    """Offline IR metrics evaluator with explicit protection for empty/all-negative pools."""

    def __init__(self, default_k: int = 5) -> None:
        if default_k < 1:
            raise EvalHarnessError("default_k must be >= 1")
        self._default_k = default_k

    def evaluate_case(self, case: EvalQueryCase, k: int | None = None) -> EvalCaseOutcome:
        cutoff = self._default_k if k is None else k
        if cutoff < 1:
            raise EvalHarnessError("k must be >= 1")
        rel_set = set(case.relevant_ids)
        if not rel_set:
            return EvalCaseOutcome(
                query_id=case.query_id,
                bucket=case.bucket,
                status=STATUS_EMPTY_RELEVANT_SET,
                recall_at_k=0.0,
                mrr=0.0,
                ndcg_at_k=0.0,
                hit_count_at_k=0,
            )
        if not case.retrieved_ids:
            return EvalCaseOutcome(
                query_id=case.query_id,
                bucket=case.bucket,
                status=STATUS_EMPTY_HIT_POOL,
                recall_at_k=0.0,
                mrr=0.0,
                ndcg_at_k=0.0,
                hit_count_at_k=0,
            )
        top_k = _dedup_ordered(case.retrieved_ids)[:cutoff]
        hit_count = sum(1 for cid in top_k if cid in rel_set)
        all_hits = sum(1 for cid in _dedup_ordered(case.retrieved_ids) if cid in rel_set)
        if all_hits == 0:
            return EvalCaseOutcome(
                query_id=case.query_id,
                bucket=case.bucket,
                status=STATUS_ALL_NEGATIVE_BUCKET,
                recall_at_k=0.0,
                mrr=0.0,
                ndcg_at_k=0.0,
                hit_count_at_k=0,
            )
        recall = compute_recall_at_k(case.retrieved_ids, case.relevant_ids, cutoff)
        mrr = compute_mrr(case.retrieved_ids, case.relevant_ids, cutoff)
        ndcg = compute_ndcg_at_k(case.retrieved_ids, case.relevant_ids, cutoff)
        return EvalCaseOutcome(
            query_id=case.query_id,
            bucket=case.bucket,
            status=STATUS_OK,
            recall_at_k=round(recall, 8),
            mrr=round(mrr, 8),
            ndcg_at_k=round(ndcg, 8),
            hit_count_at_k=hit_count,
        )

    def evaluate(
        self,
        raw_cases: Iterable[EvalQueryCase | dict],
        k: int | None = None,
    ) -> EvalSummaryReport:
        cutoff = self._default_k if k is None else k
        if cutoff < 1:
            raise EvalHarnessError("k must be >= 1")
        outcomes: list[EvalCaseOutcome] = []
        for item in raw_cases:
            case = item if isinstance(item, EvalQueryCase) else EvalQueryCase.from_dict(item)
            outcomes.append(self.evaluate_case(case, k=cutoff))

        total = len(outcomes)
        if total == 0:
            return EvalSummaryReport(
                k=cutoff,
                total_cases=0,
                mean_recall_at_k=0.0,
                mean_mrr=0.0,
                mean_ndcg_at_k=0.0,
                empty_hit_pool_count=0,
                empty_relevant_set_count=0,
                all_negative_bucket_count=0,
                bucket_breakdown={},
                case_outcomes=(),
            )

        empty_hit = sum(1 for o in outcomes if o.status == STATUS_EMPTY_HIT_POOL)
        empty_rel = sum(1 for o in outcomes if o.status == STATUS_EMPTY_RELEVANT_SET)
        all_neg = sum(1 for o in outcomes if o.status == STATUS_ALL_NEGATIVE_BUCKET)

        grouped: dict[str, list[EvalCaseOutcome]] = {}
        for out in outcomes:
            grouped.setdefault(out.bucket, []).append(out)

        bucket_breakdown: dict[str, dict] = {}
        for bucket, items in sorted(grouped.items()):
            cnt = len(items)
            bucket_breakdown[bucket] = {
                "count": cnt,
                "mean_recall_at_k": round(sum(x.recall_at_k for x in items) / cnt, 8),
                "mean_mrr": round(sum(x.mrr for x in items) / cnt, 8),
                "mean_ndcg_at_k": round(sum(x.ndcg_at_k for x in items) / cnt, 8),
                "statuses": sorted({x.status for x in items}),
            }

        return EvalSummaryReport(
            k=cutoff,
            total_cases=total,
            mean_recall_at_k=round(sum(o.recall_at_k for o in outcomes) / total, 8),
            mean_mrr=round(sum(o.mrr for o in outcomes) / total, 8),
            mean_ndcg_at_k=round(sum(o.ndcg_at_k for o in outcomes) / total, 8),
            empty_hit_pool_count=empty_hit,
            empty_relevant_set_count=empty_rel,
            all_negative_bucket_count=all_neg,
            bucket_breakdown=bucket_breakdown,
            case_outcomes=tuple(outcomes),
        )
