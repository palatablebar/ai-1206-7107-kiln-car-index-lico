from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Iterable

from kiln_car_index.kiln_delta_ingestor.contracts import (
    CanonicalKilnCar,
    IngestBatchReport,
    KilnDeltaError,
    KilnDeltaEvent,
)

_WHITESPACE_RE = re.compile(r"\s+")
_KC_PATTERN = re.compile(r"^KC-\d+$", re.IGNORECASE)


def normalize_alias_token(raw_alias: str) -> str:
    """Normalize kiln car aliases across Unicode forms and casing."""
    cleaned = unicodedata.normalize("NFKC", raw_alias).strip()
    cleaned = _WHITESPACE_RE.sub("", cleaned)
    if not cleaned:
        raise KilnDeltaError("Alias token cannot be empty after normalization")
    return cleaned


def _canonical_sort_priority(label: str) -> tuple[int, int, str]:
    upper = label.upper()
    if _KC_PATTERN.match(upper):
        return (0, len(upper), upper)
    if upper.isascii():
        return (1, len(upper), upper)
    return (2, len(label), label)


class AliasEquivalenceUnionFind:
    """Disjoint-set equivalence registry for multi-alias kiln car identifiers."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._raw_display: dict[str, str] = {}
        self._preferred_roots: dict[str, str] = {}

    def register(self, raw_alias: str) -> str:
        norm = normalize_alias_token(raw_alias)
        key = norm.casefold()
        if key not in self._parent:
            self._parent[key] = key
            self._raw_display[key] = norm
        else:
            existing = self._raw_display[key]
            if _canonical_sort_priority(norm) < _canonical_sort_priority(existing):
                self._raw_display[key] = norm
        return key

    def find(self, key: str) -> str:
        root = key
        while self._parent[root] != root:
            root = self._parent[root]
        cur = key
        while cur != root:
            nxt = self._parent[cur]
            self._parent[cur] = root
            cur = nxt
        return root

    def union(self, alias_a: str, alias_b: str, preferred_root: str | None = None) -> str:
        key_a = self.register(alias_a)
        key_b = self.register(alias_b)
        root_a = self.find(key_a)
        root_b = self.find(key_b)
        if root_a == root_b:
            chosen = root_a
        else:
            disp_a = self._raw_display[root_a]
            disp_b = self._raw_display[root_b]
            if _canonical_sort_priority(disp_a) <= _canonical_sort_priority(disp_b):
                self._parent[root_b] = root_a
                chosen = root_a
            else:
                self._parent[root_a] = root_b
                chosen = root_b
        if preferred_root:
            pref_key = self.register(preferred_root)
            pref_root = self.find(pref_key)
            if pref_root != chosen:
                self._parent[chosen] = pref_root
                chosen = pref_root
            self._preferred_roots[chosen] = normalize_alias_token(preferred_root)
        return chosen

    def register_cluster(self, aliases: Iterable[str], preferred_root: str | None = None) -> str:
        items = [a for a in aliases if isinstance(a, str) and a.strip()]
        if not items and not preferred_root:
            raise KilnDeltaError("Alias cluster must contain at least one non-empty alias")
        anchor = preferred_root or items[0]
        anchor_key = self.register(anchor)
        for item in items:
            self.union(anchor, item, preferred_root=preferred_root)
        return self.canonical_for(anchor_key)

    def canonical_for(self, raw_alias: str) -> str:
        key = normalize_alias_token(raw_alias).casefold()
        if key not in self._parent:
            return normalize_alias_token(raw_alias)
        root = self.find(key)
        if root in self._preferred_roots:
            return self._preferred_roots[root]
        members = [
            self._raw_display[k]
            for k in self._parent
            if self.find(k) == root
        ]
        members.sort(key=_canonical_sort_priority)
        return members[0]

    def classes(self) -> dict[str, tuple[str, ...]]:
        grouped: dict[str, list[str]] = {}
        for key in self._parent:
            canonical = self.canonical_for(self._raw_display[key])
            grouped.setdefault(canonical, []).append(self._raw_display[key])
        return {
            canonical: tuple(sorted(set(vals), key=_canonical_sort_priority))
            for canonical, vals in sorted(grouped.items())
        }


class KilnDeltaIngestor:
    """Order-invariant delta stream parser and alias equivalence merger."""

    def __init__(self, alias_clusters: Iterable[Iterable[str]] | None = None) -> None:
        self._registry = AliasEquivalenceUnionFind()
        if alias_clusters:
            for cluster in alias_clusters:
                cluster_list = list(cluster)
                if cluster_list:
                    self._registry.register_cluster(cluster_list)

    def register_alias_cluster(
        self, aliases: Iterable[str], preferred_root: str | None = None
    ) -> str:
        return self._registry.register_cluster(aliases, preferred_root=preferred_root)

    def resolve_car_id(self, alias: str) -> str:
        return self._registry.canonical_for(alias)

    def parse_events(self, raw_events: Iterable[dict | KilnDeltaEvent]) -> list[KilnDeltaEvent]:
        parsed: list[KilnDeltaEvent] = []
        for item in raw_events:
            if isinstance(item, KilnDeltaEvent):
                parsed.append(item)
            elif isinstance(item, dict):
                parsed.append(KilnDeltaEvent.from_dict(item))
            else:
                raise KilnDeltaError("Each delta event must be a dict or KilnDeltaEvent")
        return parsed

    def _absorb_event_aliases(self, events: list[KilnDeltaEvent]) -> None:
        for ev in events:
            self._registry.register(ev.car_alias)
            if ev.canonical_hint:
                self._registry.union(ev.car_alias, ev.canonical_hint, preferred_root=ev.canonical_hint)
            for member in ev.alias_group:
                self._registry.union(ev.car_alias, member, preferred_root=ev.canonical_hint)

    def ingest(
        self,
        raw_events: Iterable[dict | KilnDeltaEvent],
        base_cars: dict[str, CanonicalKilnCar] | None = None,
    ) -> IngestBatchReport:
        events = self.parse_events(raw_events)
        if base_cars:
            for car in base_cars.values():
                self._registry.register_cluster(
                    list(car.aliases) + [car.car_id], preferred_root=car.car_id
                )
        self._absorb_event_aliases(events)

        grouped_events: dict[str, list[KilnDeltaEvent]] = {}
        for ev in events:
            canonical_id = self._registry.canonical_for(ev.car_alias)
            grouped_events.setdefault(canonical_id, []).append(ev)

        merged_cars: dict[str, CanonicalKilnCar] = {}
        if base_cars:
            for old_id, old_car in base_cars.items():
                canonical_id = self._registry.canonical_for(old_id)
                merged_cars[canonical_id] = old_car

        equivalence_classes = self._registry.classes()
        for canonical_id, ev_list in sorted(grouped_events.items()):
            ev_list_sorted = sorted(
                ev_list,
                key=lambda e: (e.logical_seq, e.updated_ts, e.event_id),
            )
            prior = merged_cars.get(canonical_id)
            zone_history_set: set[str] = set(prior.zone_history) if prior else set()
            aliases_set: set[str] = set(prior.aliases) if prior else set()
            aliases_set.update(equivalence_classes.get(canonical_id, (canonical_id,)))
            current = prior
            for ev in ev_list_sorted:
                aliases_set.add(normalize_alias_token(ev.car_alias))
                for al in ev.alias_group:
                    aliases_set.add(normalize_alias_token(al))
                zone_history_set.add(ev.firing_zone)
                if current is not None and (ev.logical_seq, ev.updated_ts, ev.event_id) < (
                    current.logical_seq,
                    current.updated_ts,
                    current.last_event_id,
                ):
                    continue
                current = CanonicalKilnCar(
                    car_id=canonical_id,
                    aliases=tuple(sorted(aliases_set, key=_canonical_sort_priority)),
                    kiln_track=ev.kiln_track,
                    slot_index=ev.slot_index,
                    firing_zone=ev.firing_zone,
                    atmosphere=ev.atmosphere,
                    batts_spec=ev.batts_spec,
                    load_weight_kg=round(ev.load_weight_kg, 6),
                    ware_density_g_cm3=round(ev.ware_density_g_cm3, 6),
                    zone_temps_c=tuple(round(t, 4) for t in ev.zone_temps_c),
                    zone_history=tuple(sorted(zone_history_set)),
                    logical_seq=ev.logical_seq,
                    updated_ts=ev.updated_ts,
                    last_event_id=ev.event_id,
                    active=(ev.op == "upsert"),
                )
            if current is not None:
                merged_cars[canonical_id] = CanonicalKilnCar(
                    car_id=canonical_id,
                    aliases=tuple(sorted(aliases_set, key=_canonical_sort_priority)),
                    kiln_track=current.kiln_track,
                    slot_index=current.slot_index,
                    firing_zone=current.firing_zone,
                    atmosphere=current.atmosphere,
                    batts_spec=current.batts_spec,
                    load_weight_kg=current.load_weight_kg,
                    ware_density_g_cm3=current.ware_density_g_cm3,
                    zone_temps_c=current.zone_temps_c,
                    zone_history=tuple(sorted(zone_history_set)),
                    logical_seq=current.logical_seq,
                    updated_ts=current.updated_ts,
                    last_event_id=current.last_event_id,
                    active=current.active,
                )

        ordered_cars = {cid: merged_cars[cid] for cid in sorted(merged_cars)}
        serialized = json.dumps(
            {cid: car.to_dict() for cid, car in ordered_cars.items()},
            sort_keys=True,
            ensure_ascii=False,
        )
        state_digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        alias_map: dict[str, str] = {}
        for cid, car in ordered_cars.items():
            alias_map[cid] = cid
            for al in car.aliases:
                alias_map[al] = cid

        active_count = sum(1 for c in ordered_cars.values() if c.active)
        retired_count = len(ordered_cars) - active_count
        return IngestBatchReport(
            ingested_events=len(events),
            canonical_car_count=len(ordered_cars),
            active_car_count=active_count,
            retired_car_count=retired_count,
            merged_equivalence_classes=len(equivalence_classes),
            state_digest=state_digest,
            cars=ordered_cars,
            alias_to_canonical=alias_map,
        )
