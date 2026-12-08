from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class FiringZoneIndexError(ValueError):
    """Raised when an inverted index segment build or lookup fails validation."""


@dataclass(frozen=True)
class ZoneCarProfile:
    car_id: str
    kiln_track: str
    slot_index: int
    firing_zone: str
    zone_history: tuple[str, ...]
    atmosphere: str
    batts_spec: str
    load_weight_kg: float
    ware_density_g_cm3: float
    zone_temps_c: tuple[float, ...]
    updated_ts: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "car_id": self.car_id,
            "kiln_track": self.kiln_track,
            "slot_index": self.slot_index,
            "firing_zone": self.firing_zone,
            "zone_history": list(self.zone_history),
            "atmosphere": self.atmosphere,
            "batts_spec": self.batts_spec,
            "load_weight_kg": self.load_weight_kg,
            "ware_density_g_cm3": self.ware_density_g_cm3,
            "zone_temps_c": list(self.zone_temps_c),
            "updated_ts": self.updated_ts,
        }


@dataclass(frozen=True)
class InvertedSegmentView:
    epoch: int
    config_hash: str
    policy_version: str
    car_profiles: dict[str, ZoneCarProfile]
    zone_postings: dict[str, tuple[str, ...]]
    atmosphere_postings: dict[str, tuple[str, ...]]
    batts_postings: dict[str, tuple[str, ...]]
    track_postings: dict[str, tuple[str, ...]]
    doc_freqs: dict[str, int]
    avg_zone_tokens: float
    zone_weights: dict[str, float] = field(default_factory=dict)

    def posting_count(self) -> int:
        return sum(len(v) for v in self.zone_postings.values())

    def to_summary(self) -> dict[str, Any]:
        return {
            "epoch": self.epoch,
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "active_cars": len(self.car_profiles),
            "zone_terms": len(self.zone_postings),
            "atmosphere_terms": len(self.atmosphere_postings),
            "batts_terms": len(self.batts_postings),
            "total_zone_postings": self.posting_count(),
        }


@dataclass(frozen=True)
class ZoneIndexStats:
    active_config_hash: str
    cached_segments: int
    cache_hits: int
    cache_misses: int
    invalidation_count: int
