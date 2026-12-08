from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


class KilnYieldError(ValueError):
    """Raised when yield scoring inputs contain invalid numbers or empty logits."""


@dataclass(frozen=True)
class CarYieldInput:
    car_id: str
    rrf_score: float
    zone_temps_c: tuple[float, ...]
    ware_density_g_cm3: float
    load_weight_kg: float
    valid_mask: tuple[bool, ...] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.car_id, str) or not self.car_id.strip():
            raise KilnYieldError("car_id must be a non-empty string")
        if not math.isfinite(self.rrf_score) or self.rrf_score < 0.0:
            raise KilnYieldError("rrf_score must be finite and >= 0")
        if not self.zone_temps_c:
            raise KilnYieldError("zone_temps_c must not be empty")
        if self.valid_mask is not None and len(self.valid_mask) != len(self.zone_temps_c):
            raise KilnYieldError("valid_mask length must match zone_temps_c length")
        for idx, val in enumerate(self.zone_temps_c):
            is_valid = True if self.valid_mask is None else bool(self.valid_mask[idx])
            if is_valid and not math.isfinite(val):
                raise KilnYieldError(f"zone_temps_c[{idx}] must be finite on valid positions")
        if self.valid_mask is not None and not any(self.valid_mask):
            raise KilnYieldError("valid_mask must contain at least one True position")
        if not math.isfinite(self.ware_density_g_cm3) or self.ware_density_g_cm3 <= 0.0:
            raise KilnYieldError("ware_density_g_cm3 must be > 0")
        if not math.isfinite(self.load_weight_kg) or self.load_weight_kg <= 0.0:
            raise KilnYieldError("load_weight_kg must be > 0")

    def active_temperatures(self) -> tuple[float, ...]:
        if self.valid_mask is None:
            return self.zone_temps_c
        return tuple(
            float(val)
            for val, keep in zip(self.zone_temps_c, self.valid_mask)
            if keep
        )


@dataclass(frozen=True)
class RankedCarYield:
    car_id: str
    yield_probability: float
    logsumexp_score: float
    thermal_stability_logit: float
    expected_yield_score: float
    sequence_mean_temp: float
    sequence_std_temp: float
    valid_steps: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "car_id": self.car_id,
            "yield_probability": self.yield_probability,
            "logsumexp_score": self.logsumexp_score,
            "thermal_stability_logit": self.thermal_stability_logit,
            "expected_yield_score": self.expected_yield_score,
            "sequence_mean_temp": self.sequence_mean_temp,
            "sequence_std_temp": self.sequence_std_temp,
            "valid_steps": self.valid_steps,
        }
