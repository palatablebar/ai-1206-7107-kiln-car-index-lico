from __future__ import annotations

from dataclasses import dataclass
from typing import Any

STATUS_OK = "OK"
STATUS_EMPTY_HIT_POOL = "EMPTY_HIT_POOL"
STATUS_EMPTY_RELEVANT_SET = "EMPTY_RELEVANT_SET"
STATUS_ALL_NEGATIVE_BUCKET = "ALL_NEGATIVE_BUCKET"


class EvalHarnessError(ValueError):
    """Raised when evaluation query inputs or top-k thresholds are invalid."""


@dataclass(frozen=True)
class EvalQueryCase:
    query_id: str
    retrieved_ids: tuple[str, ...]
    relevant_ids: tuple[str, ...]
    bucket: str = "default"

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> EvalQueryCase:
        if not isinstance(payload, dict):
            raise EvalHarnessError("Eval case must be a JSON object")
        query_id = str(payload.get("query_id", "")).strip()
        if not query_id:
            raise EvalHarnessError("query_id must be a non-empty string")
        raw_ret = payload.get("retrieved_ids")
        raw_rel = payload.get("relevant_ids")
        if not isinstance(raw_ret, list) or not isinstance(raw_rel, list):
            raise EvalHarnessError("retrieved_ids and relevant_ids must be lists")
        ret_ids = tuple(str(x).strip() for x in raw_ret if str(x).strip())
        rel_ids = tuple(str(x).strip() for x in raw_rel if str(x).strip())
        bucket = str(payload.get("bucket", "default")).strip() or "default"
        return cls(
            query_id=query_id,
            retrieved_ids=ret_ids,
            relevant_ids=rel_ids,
            bucket=bucket,
        )


@dataclass(frozen=True)
class EvalCaseOutcome:
    query_id: str
    bucket: str
    status: str
    recall_at_k: float
    mrr: float
    ndcg_at_k: float
    hit_count_at_k: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "bucket": self.bucket,
            "status": self.status,
            "recall_at_k": self.recall_at_k,
            "mrr": self.mrr,
            "ndcg_at_k": self.ndcg_at_k,
            "hit_count_at_k": self.hit_count_at_k,
        }


@dataclass(frozen=True)
class EvalSummaryReport:
    k: int
    total_cases: int
    mean_recall_at_k: float
    mean_mrr: float
    mean_ndcg_at_k: float
    empty_hit_pool_count: int
    empty_relevant_set_count: int
    all_negative_bucket_count: int
    bucket_breakdown: dict[str, dict[str, Any]]
    case_outcomes: tuple[EvalCaseOutcome, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "total_cases": self.total_cases,
            "mean_recall_at_k": self.mean_recall_at_k,
            "mean_mrr": self.mean_mrr,
            "mean_ndcg_at_k": self.mean_ndcg_at_k,
            "empty_hit_pool_count": self.empty_hit_pool_count,
            "empty_relevant_set_count": self.empty_relevant_set_count,
            "all_negative_bucket_count": self.all_negative_bucket_count,
            "bucket_breakdown": dict(self.bucket_breakdown),
            "case_outcomes": [item.to_dict() for item in self.case_outcomes],
        }
