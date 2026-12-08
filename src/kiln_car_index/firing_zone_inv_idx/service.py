from __future__ import annotations

import hashlib
import json
import math
from typing import Iterable, Mapping

from kiln_car_index.firing_zone_inv_idx.contracts import (
    FiringZoneIndexError,
    InvertedSegmentView,
    ZoneCarProfile,
    ZoneIndexStats,
)
from kiln_car_index.kiln_delta_ingestor.contracts import CanonicalKilnCar


def compute_config_hash(
    epoch: int,
    policy_version: str,
    zone_weights: Mapping[str, float] | None = None,
    state_digest: str = "",
) -> str:
    """Compute a deterministic generation config_hash isolating index views."""
    payload = {
        "epoch": int(epoch),
        "policy_version": str(policy_version),
        "zone_weights": {
            str(k): round(float(v), 6)
            for k, v in sorted((zone_weights or {}).items())
        },
        "state_digest": str(state_digest),
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


class FiringZoneInvertedIndex:
    """Epoch-isolated inverted index over tunnel kiln zones, atmospheres, and batts."""

    def __init__(
        self,
        policy_version: str = "kiln-index-v1",
        zone_weights: Mapping[str, float] | None = None,
    ) -> None:
        self._policy_version = policy_version
        self._zone_weights = {
            str(k): float(v) for k, v in (zone_weights or {}).items()
        }
        self._segments: dict[str, InvertedSegmentView] = {}
        self._epoch_to_hash: dict[int, str] = {}
        self._active_hash: str = ""
        self._query_cache: dict[tuple[str, tuple[str, ...], str | None, str | None], dict[str, float]] = {}
        self._cache_hits = 0
        self._cache_misses = 0
        self._invalidation_count = 0

    @property
    def active_config_hash(self) -> str:
        return self._active_hash

    def build_segment(
        self,
        cars: Iterable[CanonicalKilnCar],
        epoch: int,
        state_digest: str = "",
        activate: bool = True,
    ) -> InvertedSegmentView:
        if epoch < 0:
            raise FiringZoneIndexError("Epoch must be >= 0")
        profiles: dict[str, ZoneCarProfile] = {}
        zone_map: dict[str, set[str]] = {}
        atmo_map: dict[str, set[str]] = {}
        batts_map: dict[str, set[str]] = {}
        track_map: dict[str, set[str]] = {}
        token_lengths: list[int] = []

        for car in sorted(cars, key=lambda c: c.car_id):
            if not car.active:
                continue
            zones = tuple(sorted({car.firing_zone, *car.zone_history}))
            profile = ZoneCarProfile(
                car_id=car.car_id,
                kiln_track=car.kiln_track,
                slot_index=car.slot_index,
                firing_zone=car.firing_zone,
                zone_history=zones,
                atmosphere=car.atmosphere,
                batts_spec=car.batts_spec,
                load_weight_kg=car.load_weight_kg,
                ware_density_g_cm3=car.ware_density_g_cm3,
                zone_temps_c=car.zone_temps_c,
                updated_ts=car.updated_ts,
            )
            profiles[car.car_id] = profile
            token_lengths.append(len(zones))
            for z in zones:
                zone_map.setdefault(z, set()).add(car.car_id)
            atmo_map.setdefault(car.atmosphere, set()).add(car.car_id)
            batts_map.setdefault(car.batts_spec, set()).add(car.car_id)
            track_map.setdefault(car.kiln_track, set()).add(car.car_id)

        cfg_hash = compute_config_hash(
            epoch=epoch,
            policy_version=self._policy_version,
            zone_weights=self._zone_weights,
            state_digest=state_digest,
        )
        zone_postings = {k: tuple(sorted(v)) for k, v in sorted(zone_map.items())}
        atmo_postings = {k: tuple(sorted(v)) for k, v in sorted(atmo_map.items())}
        batts_postings = {k: tuple(sorted(v)) for k, v in sorted(batts_map.items())}
        track_postings = {k: tuple(sorted(v)) for k, v in sorted(track_map.items())}
        doc_freqs = {k: len(v) for k, v in zone_postings.items()}
        avg_tokens = (sum(token_lengths) / len(token_lengths)) if token_lengths else 1.0

        segment = InvertedSegmentView(
            epoch=epoch,
            config_hash=cfg_hash,
            policy_version=self._policy_version,
            car_profiles=profiles,
            zone_postings=zone_postings,
            atmosphere_postings=atmo_postings,
            batts_postings=batts_postings,
            track_postings=track_postings,
            doc_freqs=doc_freqs,
            avg_zone_tokens=avg_tokens,
            zone_weights=dict(self._zone_weights),
        )
        self._segments[cfg_hash] = segment
        self._epoch_to_hash[epoch] = cfg_hash
        if activate:
            self._active_hash = cfg_hash
        return segment

    def activate_config(self, config_hash: str) -> InvertedSegmentView:
        if config_hash not in self._segments:
            raise FiringZoneIndexError(f"Unknown config_hash '{config_hash}'")
        self._active_hash = config_hash
        return self._segments[config_hash]

    def get_segment(self, config_hash: str | None = None) -> InvertedSegmentView:
        target = config_hash or self._active_hash
        if not target or target not in self._segments:
            raise FiringZoneIndexError("No matching inverted index segment for config_hash")
        return self._segments[target]

    def get_segment_by_epoch(self, epoch: int) -> InvertedSegmentView | None:
        cfg_hash = self._epoch_to_hash.get(epoch)
        if not cfg_hash:
            return None
        return self._segments.get(cfg_hash)

    def invalidate_cache(self, retain_hash: str | None = None) -> int:
        """Drop stale query cache entries and unretained old segment caches."""
        removed = len(self._query_cache)
        self._query_cache.clear()
        if retain_hash is not None:
            stale_hashes = [h for h in list(self._segments) if h != retain_hash]
            for h in stale_hashes:
                seg = self._segments.pop(h)
                if self._epoch_to_hash.get(seg.epoch) == h:
                    self._epoch_to_hash.pop(seg.epoch, None)
                removed += 1
            if retain_hash in self._segments:
                self._active_hash = retain_hash
        self._invalidation_count += 1
        return removed

    def query_candidates(
        self,
        query_zones: Iterable[str],
        atmosphere: str | None = None,
        batts_spec: str | None = None,
        config_hash: str | None = None,
    ) -> dict[str, float]:
        segment = self.get_segment(config_hash)
        zones_norm = tuple(sorted({z.strip() for z in query_zones if z and z.strip()}))
        if not zones_norm:
            raise FiringZoneIndexError("query_zones must contain at least one zone token")
        atmo_norm = atmosphere.strip().lower() if atmosphere else None
        batts_norm = batts_spec.strip() if batts_spec else None

        cache_key = (segment.config_hash, zones_norm, atmo_norm, batts_norm)
        if cache_key in self._query_cache:
            self._cache_hits += 1
            return dict(self._query_cache[cache_key])
        self._cache_misses += 1

        candidate_ids: set[str] = set()
        for zone in zones_norm:
            candidate_ids.update(segment.zone_postings.get(zone, ()))
        if atmo_norm:
            allowed_atmo = set(segment.atmosphere_postings.get(atmo_norm, ()))
            candidate_ids &= allowed_atmo
        if batts_norm:
            allowed_batts = set(segment.batts_postings.get(batts_norm, ()))
            candidate_ids &= allowed_batts

        total_docs = max(len(segment.car_profiles), 1)
        k1 = 1.2
        b = 0.75
        scores: dict[str, float] = {}
        for cid in sorted(candidate_ids):
            profile = segment.car_profiles[cid]
            doc_len = max(len(profile.zone_history), 1)
            score = 0.0
            for zone in zones_norm:
                tf = 1.5 if profile.firing_zone == zone else (1.0 if zone in profile.zone_history else 0.0)
                if tf <= 0.0:
                    continue
                df = segment.doc_freqs.get(zone, 0)
                idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
                denom = tf + k1 * (1.0 - b + b * (doc_len / max(segment.avg_zone_tokens, 1.0)))
                weight = segment.zone_weights.get(zone, 1.0)
                score += weight * idf * (tf * (k1 + 1.0)) / max(denom, 1e-9)
            if score > 0.0:
                scores[cid] = round(score, 8)

        self._query_cache[cache_key] = dict(scores)
        return scores

    def stats(self) -> ZoneIndexStats:
        return ZoneIndexStats(
            active_config_hash=self._active_hash,
            cached_segments=len(self._segments),
            cache_hits=self._cache_hits,
            cache_misses=self._cache_misses,
            invalidation_count=self._invalidation_count,
        )
