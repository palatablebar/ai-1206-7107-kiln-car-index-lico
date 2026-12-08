from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

ALLOWED_ATMOSPHERES = frozenset({"oxidation", "reduction", "neutral"})
ALLOWED_OPS = frozenset({"upsert", "retire"})


class KilnDeltaError(ValueError):
    """Raised when a kiln car delta event violates schema or numeric bounds."""


def _require_non_empty_str(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise KilnDeltaError(f"Field '{field_name}' must be a non-empty string")
    return raw.strip()


def _require_positive_float(raw: Any, field_name: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise KilnDeltaError(f"Field '{field_name}' must be numeric")
    value = float(raw)
    if not math.isfinite(value) or value <= 0.0:
        raise KilnDeltaError(f"Field '{field_name}' must be finite and > 0")
    return value


def _require_non_negative_int(raw: Any, field_name: str, minimum: int = 0) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise KilnDeltaError(f"Field '{field_name}' must be an integer")
    if raw < minimum:
        raise KilnDeltaError(f"Field '{field_name}' must be >= {minimum}")
    return raw


@dataclass(frozen=True)
class KilnDeltaEvent:
    event_id: str
    car_alias: str
    kiln_track: str
    slot_index: int
    firing_zone: str
    atmosphere: str
    batts_spec: str
    load_weight_kg: float
    ware_density_g_cm3: float
    zone_temps_c: tuple[float, ...]
    logical_seq: int
    updated_ts: int
    op: str = "upsert"
    canonical_hint: str | None = None
    alias_group: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> KilnDeltaEvent:
        if not isinstance(payload, dict):
            raise KilnDeltaError("Delta event payload must be a JSON object")
        event_id = _require_non_empty_str(payload.get("event_id"), "event_id")
        car_alias = _require_non_empty_str(payload.get("car_alias"), "car_alias")
        kiln_track = _require_non_empty_str(payload.get("kiln_track"), "kiln_track")
        slot_index = _require_non_negative_int(payload.get("slot_index"), "slot_index", minimum=1)
        firing_zone = _require_non_empty_str(payload.get("firing_zone"), "firing_zone")
        atmosphere = _require_non_empty_str(payload.get("atmosphere"), "atmosphere").lower()
        if atmosphere not in ALLOWED_ATMOSPHERES:
            raise KilnDeltaError(f"Unsupported atmosphere '{atmosphere}'")
        batts_spec = _require_non_empty_str(payload.get("batts_spec"), "batts_spec")
        load_weight_kg = _require_positive_float(payload.get("load_weight_kg"), "load_weight_kg")
        ware_density_g_cm3 = _require_positive_float(
            payload.get("ware_density_g_cm3"), "ware_density_g_cm3"
        )
        raw_temps = payload.get("zone_temps_c")
        if not isinstance(raw_temps, list) or not raw_temps:
            raise KilnDeltaError("Field 'zone_temps_c' must be a non-empty list of numbers")
        parsed_temps: list[float] = []
        for idx, item in enumerate(raw_temps):
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise KilnDeltaError(f"zone_temps_c[{idx}] must be numeric")
            temp_val = float(item)
            if not math.isfinite(temp_val) or temp_val < 0.0 or temp_val > 2200.0:
                raise KilnDeltaError(f"zone_temps_c[{idx}] out of valid range [0, 2200]")
            parsed_temps.append(temp_val)
        logical_seq = _require_non_negative_int(payload.get("logical_seq"), "logical_seq", minimum=0)
        updated_ts = _require_non_negative_int(payload.get("updated_ts"), "updated_ts", minimum=0)
        op = _require_non_empty_str(payload.get("op", "upsert"), "op").lower()
        if op not in ALLOWED_OPS:
            raise KilnDeltaError(f"Unsupported op '{op}'")
        raw_hint = payload.get("canonical_hint")
        canonical_hint = raw_hint.strip() if isinstance(raw_hint, str) and raw_hint.strip() else None
        raw_aliases = payload.get("alias_group", [])
        if not isinstance(raw_aliases, list):
            raise KilnDeltaError("Field 'alias_group' must be a list when provided")
        alias_list: list[str] = []
        for item in raw_aliases:
            if not isinstance(item, str) or not item.strip():
                raise KilnDeltaError("All alias_group entries must be non-empty strings")
            alias_list.append(item.strip())
        return cls(
            event_id=event_id,
            car_alias=car_alias,
            kiln_track=kiln_track,
            slot_index=slot_index,
            firing_zone=firing_zone,
            atmosphere=atmosphere,
            batts_spec=batts_spec,
            load_weight_kg=load_weight_kg,
            ware_density_g_cm3=ware_density_g_cm3,
            zone_temps_c=tuple(parsed_temps),
            logical_seq=logical_seq,
            updated_ts=updated_ts,
            op=op,
            canonical_hint=canonical_hint,
            alias_group=tuple(alias_list),
        )


@dataclass(frozen=True)
class CanonicalKilnCar:
    car_id: str
    aliases: tuple[str, ...]
    kiln_track: str
    slot_index: int
    firing_zone: str
    atmosphere: str
    batts_spec: str
    load_weight_kg: float
    ware_density_g_cm3: float
    zone_temps_c: tuple[float, ...]
    zone_history: tuple[str, ...]
    logical_seq: int
    updated_ts: int
    last_event_id: str
    active: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "car_id": self.car_id,
            "aliases": list(self.aliases),
            "kiln_track": self.kiln_track,
            "slot_index": self.slot_index,
            "firing_zone": self.firing_zone,
            "atmosphere": self.atmosphere,
            "batts_spec": self.batts_spec,
            "load_weight_kg": self.load_weight_kg,
            "ware_density_g_cm3": self.ware_density_g_cm3,
            "zone_temps_c": list(self.zone_temps_c),
            "zone_history": list(self.zone_history),
            "logical_seq": self.logical_seq,
            "updated_ts": self.updated_ts,
            "last_event_id": self.last_event_id,
            "active": self.active,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CanonicalKilnCar:
        return cls(
            car_id=str(payload["car_id"]),
            aliases=tuple(str(item) for item in payload.get("aliases", [])),
            kiln_track=str(payload["kiln_track"]),
            slot_index=int(payload["slot_index"]),
            firing_zone=str(payload["firing_zone"]),
            atmosphere=str(payload["atmosphere"]),
            batts_spec=str(payload["batts_spec"]),
            load_weight_kg=float(payload["load_weight_kg"]),
            ware_density_g_cm3=float(payload["ware_density_g_cm3"]),
            zone_temps_c=tuple(float(v) for v in payload.get("zone_temps_c", [])),
            zone_history=tuple(str(z) for z in payload.get("zone_history", [])),
            logical_seq=int(payload["logical_seq"]),
            updated_ts=int(payload["updated_ts"]),
            last_event_id=str(payload["last_event_id"]),
            active=bool(payload.get("active", True)),
        )


@dataclass(frozen=True)
class IngestBatchReport:
    ingested_events: int
    canonical_car_count: int
    active_car_count: int
    retired_car_count: int
    merged_equivalence_classes: int
    state_digest: str
    cars: dict[str, CanonicalKilnCar]
    alias_to_canonical: dict[str, str]

    def to_summary(self) -> dict[str, Any]:
        return {
            "ingested_events": self.ingested_events,
            "canonical_car_count": self.canonical_car_count,
            "active_car_count": self.active_car_count,
            "retired_car_count": self.retired_car_count,
            "merged_equivalence_classes": self.merged_equivalence_classes,
            "state_digest": self.state_digest,
            "car_ids": sorted(self.cars.keys()),
        }
