from __future__ import annotations

import math
from typing import Any

from kiln_car_index.batts_spall_revoker.service import BattsSpallRevoker
from kiln_car_index.car_slot_retriever.contracts import (
    CarSearchQuery,
    RetrievalReport,
    RetrievedCarCandidate,
    RetrieverQueryError,
)
from kiln_car_index.firing_zone_inv_idx.contracts import ZoneCarProfile
from kiln_car_index.firing_zone_inv_idx.service import FiringZoneInvertedIndex


def compute_density_compatibility(
    profile: ZoneCarProfile,
    target_density: float,
    bandwidth: float = 0.35,
    max_car_load_kg: float = 2400.0,
) -> float:
    """Compute physical compatibility between ware density and kiln car load margin."""
    if bandwidth <= 0.0 or max_car_load_kg <= 0.0:
        raise RetrieverQueryError("bandwidth and max_car_load_kg must be > 0")
    diff = (profile.ware_density_g_cm3 - target_density) / bandwidth
    density_kernel = math.exp(-0.5 * diff * diff)
    load_ratio = min(profile.load_weight_kg / max_car_load_kg, 1.0)
    load_margin = max(0.25, 1.15 - 0.35 * load_ratio)
    return round(density_kernel * load_margin, 8)


class CarSlotRetriever:
    """Two-channel heterogeneous retriever with RRF fusion and half-open revoke filtering."""

    def __init__(
        self,
        inverted_index: FiringZoneInvertedIndex,
        revoker: BattsSpallRevoker,
        rrf_k: int = 60,
        density_bandwidth: float = 0.35,
        max_car_load_kg: float = 2400.0,
    ) -> None:
        if rrf_k < 1:
            raise RetrieverQueryError("rrf_k must be >= 1")
        self._index = inverted_index
        self._revoker = revoker
        self._rrf_k = rrf_k
        self._density_bandwidth = density_bandwidth
        self._max_car_load_kg = max_car_load_kg
        self._cache: dict[tuple[Any, ...], RetrievalReport] = {}
        self._invalidation_count = 0

    def invalidate_cache(self) -> int:
        cleared = len(self._cache)
        self._cache.clear()
        self._invalidation_count += 1
        return cleared

    def cache_stats(self) -> dict[str, int]:
        return {
            "cached_queries": len(self._cache),
            "invalidation_count": self._invalidation_count,
        }

    def search(
        self,
        query: CarSearchQuery,
        config_hash: str | None = None,
    ) -> RetrievalReport:
        segment = self._index.get_segment(config_hash)
        cache_key = (
            segment.config_hash,
            tuple(sorted(query.query_zones)),
            query.target_density,
            query.query_ts,
            query.atmosphere,
            query.batts_spec,
            query.max_load_kg,
            query.top_k,
            round(query.zone_channel_scale, 8),
            round(query.density_channel_scale, 8),
        )
        if cache_key in self._cache:
            cached = self._cache[cache_key]
            return RetrievalReport(
                epoch=cached.epoch,
                config_hash=cached.config_hash,
                query_ts=cached.query_ts,
                total_candidates_before_filter=cached.total_candidates_before_filter,
                filtered_revoked_cars=cached.filtered_revoked_cars,
                cache_hit=True,
                candidates=cached.candidates,
            )

        raw_zone_scores = self._index.query_candidates(
            query_zones=query.query_zones,
            atmosphere=query.atmosphere,
            batts_spec=query.batts_spec,
            config_hash=segment.config_hash,
        )

        eligible_ids: list[str] = []
        revoked_ids: list[str] = []
        for cid in sorted(raw_zone_scores):
            profile = segment.car_profiles[cid]
            if query.max_load_kg is not None and profile.load_weight_kg > query.max_load_kg:
                continue
            if self._revoker.is_blocked(cid, query.query_ts, max_epoch=segment.epoch):
                revoked_ids.append(cid)
                continue
            eligible_ids.append(cid)

        zone_scores: dict[str, float] = {}
        density_scores: dict[str, float] = {}
        for cid in eligible_ids:
            profile = segment.car_profiles[cid]
            zone_scores[cid] = raw_zone_scores[cid] * query.zone_channel_scale
            density_scores[cid] = (
                compute_density_compatibility(
                    profile=profile,
                    target_density=query.target_density,
                    bandwidth=self._density_bandwidth,
                    max_car_load_kg=self._max_car_load_kg,
                )
                * query.density_channel_scale
            )

        zone_order = sorted(eligible_ids, key=lambda cid: (-zone_scores[cid], cid))
        density_order = sorted(eligible_ids, key=lambda cid: (-density_scores[cid], cid))
        zone_rank_map = {cid: rank for rank, cid in enumerate(zone_order, start=1)}
        density_rank_map = {cid: rank for rank, cid in enumerate(density_order, start=1)}

        candidates: list[RetrievedCarCandidate] = []
        for cid in eligible_ids:
            z_rank = zone_rank_map[cid]
            d_rank = density_rank_map[cid]
            rrf = (1.0 / (self._rrf_k + z_rank)) + (1.0 / (self._rrf_k + d_rank))
            profile = segment.car_profiles[cid]
            candidates.append(
                RetrievedCarCandidate(
                    car_id=cid,
                    rrf_score=round(rrf, 10),
                    zone_bm25_score=round(zone_scores[cid], 8),
                    density_compat_score=round(density_scores[cid], 8),
                    zone_rank=z_rank,
                    density_rank=d_rank,
                    config_hash=segment.config_hash,
                    firing_zone=profile.firing_zone,
                    atmosphere=profile.atmosphere,
                    batts_spec=profile.batts_spec,
                    load_weight_kg=profile.load_weight_kg,
                    ware_density_g_cm3=profile.ware_density_g_cm3,
                    zone_temps_c=profile.zone_temps_c,
                )
            )

        candidates.sort(key=lambda item: (-item.rrf_score, item.car_id))
        report = RetrievalReport(
            epoch=segment.epoch,
            config_hash=segment.config_hash,
            query_ts=query.query_ts,
            total_candidates_before_filter=len(raw_zone_scores),
            filtered_revoked_cars=tuple(sorted(revoked_ids)),
            cache_hit=False,
            candidates=tuple(candidates[: query.top_k]),
        )
        self._cache[cache_key] = report
        return report
