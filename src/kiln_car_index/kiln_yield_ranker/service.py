from __future__ import annotations

import math
from typing import Iterable, Sequence

from kiln_car_index.car_slot_retriever.contracts import RetrievedCarCandidate
from kiln_car_index.kiln_yield_ranker.contracts import (
    CarYieldInput,
    KilnYieldError,
    RankedCarYield,
)


def stable_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x))) via max-logit shift to avoid overflow/underflow."""
    if not logits:
        raise KilnYieldError("logits must not be empty")
    values = [float(x) for x in logits]
    if any(not math.isfinite(x) for x in values):
        raise KilnYieldError("All logits must be finite")
    max_logit = max(values)
    shifted_sum = sum(math.exp(x - max_logit) for x in values)
    return max_logit + math.log(shifted_sum)


def stable_softmax(logits: Sequence[float]) -> list[float]:
    """Compute softmax probabilities via max-logit shift."""
    if not logits:
        raise KilnYieldError("logits must not be empty")
    values = [float(x) for x in logits]
    if any(not math.isfinite(x) for x in values):
        raise KilnYieldError("All logits must be finite")
    max_logit = max(values)
    exps = [math.exp(x - max_logit) for x in values]
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        raise KilnYieldError("Softmax denominator collapsed")
    return [val / denom for val in exps]


def pad_temperature_batch(
    items: Sequence[CarYieldInput],
    pad_value: float = 0.0,
) -> list[CarYieldInput]:
    """Pad variable-length temperature sequences to max length with explicit valid_mask."""
    if not items:
        return []
    max_len = max(len(item.zone_temps_c) for item in items)
    padded: list[CarYieldInput] = []
    for item in items:
        base_temps = item.active_temperatures()
        pad_len = max_len - len(base_temps)
        new_temps = base_temps + (float(pad_value),) * pad_len
        new_mask = (True,) * len(base_temps) + (False,) * pad_len
        padded.append(
            CarYieldInput(
                car_id=item.car_id,
                rrf_score=item.rrf_score,
                zone_temps_c=new_temps,
                ware_density_g_cm3=item.ware_density_g_cm3,
                load_weight_kg=item.load_weight_kg,
                valid_mask=new_mask,
            )
        )
    return padded


class KilnYieldRanker:
    """Numerically stable yield probability scorer with strict per-sample batch invariance."""

    def __init__(
        self,
        temperature_scale: float = 1.25,
        target_peak_temp_c: float = 1280.0,
        reference_load_kg: float = 1400.0,
    ) -> None:
        if temperature_scale <= 0.0:
            raise KilnYieldError("temperature_scale must be > 0")
        self._temperature_scale = float(temperature_scale)
        self._target_peak_temp_c = float(target_peak_temp_c)
        self._reference_load_kg = float(reference_load_kg)

    def _build_logits(self, item: CarYieldInput) -> tuple[list[float], float, float, int]:
        temps = item.active_temperatures()
        n_steps = len(temps)
        mean_t = sum(temps) / n_steps
        var_t = sum((t - mean_t) ** 2 for t in temps) / n_steps
        std_t = math.sqrt(var_t)
        peak_t = max(temps)
        peak_gap = abs(peak_t - self._target_peak_temp_c) / 120.0
        load_gap = abs(item.load_weight_kg - self._reference_load_kg) / self._reference_load_kg
        density_bonus = max(0.0, 2.8 - abs(item.ware_density_g_cm3 - 2.42) * 3.0)
        stability_logit = (
            1.65 * (1.0 / (1.0 + peak_gap))
            + 0.85 * density_bonus
            + 4.5 * item.rrf_score
            - 0.0025 * std_t
            - 0.75 * load_gap
        )
        high_yield_logit = stability_logit / self._temperature_scale
        rework_logit = (0.35 * std_t / 100.0 + 0.4 * peak_gap) / self._temperature_scale
        reject_logit = (-0.9 * stability_logit) / self._temperature_scale
        return [high_yield_logit, rework_logit, reject_logit], mean_t, std_t, n_steps

    def score_single(self, item: CarYieldInput) -> RankedCarYield:
        logits, mean_t, std_t, n_steps = self._build_logits(item)
        probs = stable_softmax(logits)
        lse = stable_logsumexp(logits)
        yield_prob = probs[0]
        combined = 0.65 * yield_prob + 0.35 * min(item.rrf_score * 15.0, 1.0)
        return RankedCarYield(
            car_id=item.car_id,
            yield_probability=round(yield_prob, 10),
            logsumexp_score=round(lse, 10),
            thermal_stability_logit=round(logits[0], 10),
            expected_yield_score=round(combined, 10),
            sequence_mean_temp=round(mean_t, 8),
            sequence_std_temp=round(std_t, 8),
            valid_steps=n_steps,
        )

    def score_batch(self, items: Iterable[CarYieldInput]) -> list[RankedCarYield]:
        """Score variable-length masked items independently so padding never leaks across batch."""
        return [self.score_single(item) for item in items]

    def rank_candidates(self, candidates: Sequence[RetrievedCarCandidate]) -> list[RankedCarYield]:
        inputs = [
            CarYieldInput(
                car_id=cand.car_id,
                rrf_score=cand.rrf_score,
                zone_temps_c=cand.zone_temps_c,
                ware_density_g_cm3=cand.ware_density_g_cm3,
                load_weight_kg=cand.load_weight_kg,
            )
            for cand in candidates
        ]
        scored = self.score_batch(inputs)
        scored.sort(key=lambda r: (-r.expected_yield_score, r.car_id))
        return scored
