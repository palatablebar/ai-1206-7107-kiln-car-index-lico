from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


class RetrieverQueryError(ValueError):
    """Raised when a kiln car search query has invalid constraints."""


@dataclass(frozen=True)
class CarSearchQuery:
    query_zones: tuple[str, ...]
    target_density: float
    query_ts: int
    atmosphere: str | None = None
    batts_spec: str | None = None
    max_load_kg: float | None = None
    top_k: int = 5
    zone_channel_scale: float = 1.0
    density_channel_scale: float = 1.0

    def __post_init__(self) -> None:
        if not self.query_zones:
            raise RetrieverQueryError("query_zones must not be empty")
        if isinstance(self.target_density, bool) or not isinstance(self.target_density, (int, float)):
            raise RetrieverQueryError("target_density must be numeric")
        if not math.isfinite(self.target_density) or self.target_density <= 0.0:
            raise RetrieverQueryError("target_density must be finite and > 0")
        if isinstance(self.query_ts, bool) or not isinstance(self.query_ts, int) or self.query_ts < 0:
            raise RetrieverQueryError("query_ts must be a non-negative integer")
        if self.max_load_kg is not None:
            if isinstance(self.max_load_kg, bool) or not isinstance(self.max_load_kg, (int, float)):
                raise RetrieverQueryError("max_load_kg must be numeric")
            if not math.isfinite(self.max_load_kg) or self.max_load_kg <= 0.0:
                raise RetrieverQueryError("max_load_kg must be finite and > 0")
        if isinstance(self.top_k, bool) or not isinstance(self.top_k, int) or self.top_k < 1:
            raise RetrieverQueryError("top_k must be >= 1")
        if self.zone_channel_scale <= 0.0 or self.density_channel_scale <= 0.0:
            raise RetrieverQueryError("channel scales must be positive")

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CarSearchQuery:
        if not isinstance(payload, dict):
            raise RetrieverQueryError("Search query payload must be a JSON object")
        raw_zones = payload.get("query_zones")
        if not isinstance(raw_zones, list) or not raw_zones:
            raise RetrieverQueryError("query_zones must be a non-empty list")
        zones = tuple(str(z).strip() for z in raw_zones if isinstance(z, str) and z.strip())
        if len(zones) != len(raw_zones):
            raise RetrieverQueryError("All query_zones items must be non-empty strings")
        atmo = payload.get("atmosphere")
        atmo_clean = str(atmo).strip().lower() if isinstance(atmo, str) and atmo.strip() else None
        batts = payload.get("batts_spec")
        batts_clean = str(batts).strip() if isinstance(batts, str) and batts.strip() else None
        return cls(
            query_zones=zones,
            target_density=payload.get("target_density"),
            query_ts=payload.get("query_ts"),
            atmosphere=atmo_clean,
            batts_spec=batts_clean,
            max_load_kg=payload.get("max_load_kg"),
            top_k=payload.get("top_k", 5),
            zone_channel_scale=float(payload.get("zone_channel_scale", 1.0)),
            density_channel_scale=float(payload.get("density_channel_scale", 1.0)),
        )


@dataclass(frozen=True)
class RetrievedCarCandidate:
    car_id: str
    rrf_score: float
    zone_bm25_score: float
    density_compat_score: float
    zone_rank: int
    density_rank: int
    config_hash: str
    firing_zone: str
    atmosphere: str
    batts_spec: str
    load_weight_kg: float
    ware_density_g_cm3: float
    zone_temps_c: tuple[float, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "car_id": self.car_id,
            "rrf_score": self.rrf_score,
            "zone_bm25_score": self.zone_bm25_score,
            "density_compat_score": self.density_compat_score,
            "zone_rank": self.zone_rank,
            "density_rank": self.density_rank,
            "config_hash": self.config_hash,
            "firing_zone": self.firing_zone,
            "atmosphere": self.atmosphere,
            "batts_spec": self.batts_spec,
            "load_weight_kg": self.load_weight_kg,
            "ware_density_g_cm3": self.ware_density_g_cm3,
            "zone_temps_c": list(self.zone_temps_c),
        }


@dataclass(frozen=True)
class RetrievalReport:
    epoch: int
    config_hash: str
    query_ts: int
    total_candidates_before_filter: int
    filtered_revoked_cars: tuple[str, ...]
    cache_hit: bool
    candidates: tuple[RetrievedCarCandidate, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "epoch": self.epoch,
            "config_hash": self.config_hash,
            "query_ts": self.query_ts,
            "total_candidates_before_filter": self.total_candidates_before_filter,
            "filtered_revoked_cars": list(self.filtered_revoked_cars),
            "cache_hit": self.cache_hit,
            "candidates": [c.to_dict() for c in self.candidates],
        }
