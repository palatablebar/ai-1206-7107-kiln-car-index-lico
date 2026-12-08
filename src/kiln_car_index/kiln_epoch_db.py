from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any


class KilnEpochDbError(RuntimeError):
    """Base error for SQLite WAL epoch persistence operations."""


class StaleEpochConflictError(KilnEpochDbError):
    """Raised when expected_epoch does not match current_epoch inside BEGIN IMMEDIATE."""


class EpochSnapshotMissingError(KilnEpochDbError):
    """Raised when a target historical epoch snapshot does not exist."""


@dataclass(frozen=True)
class EpochSnapshotRecord:
    epoch: int
    buffer_slot: str
    config_hash: str
    state_digest: str
    cars_payload: list[dict[str, Any]]
    revokes_payload: list[dict[str, Any]]
    operator: str
    note: str
    created_ts: int


@dataclass(frozen=True)
class EpochControlState:
    current_epoch: int
    active_buffer: str
    active_config_hash: str
    updated_ts: int
    snapshot_count: int


class KilnEpochDB:
    """SQLite WAL state store enforcing monotonic epoch switches via BEGIN IMMEDIATE."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        if str(self._db_path) != ":memory:":
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._initialize_schema()

    def _initialize_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS epoch_control (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    current_epoch INTEGER NOT NULL,
                    active_buffer TEXT NOT NULL,
                    active_config_hash TEXT NOT NULL,
                    updated_ts INTEGER NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS epoch_snapshots (
                    epoch INTEGER PRIMARY KEY,
                    buffer_slot TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    state_digest TEXT NOT NULL,
                    cars_json TEXT NOT NULL,
                    revokes_json TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    note TEXT NOT NULL,
                    created_ts INTEGER NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_ledger (
                    seq INTEGER PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    epoch INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    payload_digest TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL,
                    created_ts INTEGER NOT NULL,
                    summary_json TEXT NOT NULL
                );
                """
            )
            row = cur.execute("SELECT current_epoch FROM epoch_control WHERE id = 1").fetchone()
            if row is None:
                now_ts = int(time.time())
                cur.execute(
                    """
                    INSERT INTO epoch_control (id, current_epoch, active_buffer, active_config_hash, updated_ts)
                    VALUES (1, 0, 'slot_a', 'genesis', ?)
                    """,
                    (now_ts,),
                )
            cur.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_control_state(self) -> EpochControlState:
        with self._lock:
            row = self._conn.execute(
                "SELECT current_epoch, active_buffer, active_config_hash, updated_ts FROM epoch_control WHERE id = 1"
            ).fetchone()
            cnt_row = self._conn.execute("SELECT COUNT(*) AS cnt FROM epoch_snapshots").fetchone()
            if row is None:
                raise KilnEpochDbError("epoch_control row missing")
            return EpochControlState(
                current_epoch=int(row["current_epoch"]),
                active_buffer=str(row["active_buffer"]),
                active_config_hash=str(row["active_config_hash"]),
                updated_ts=int(row["updated_ts"]),
                snapshot_count=int(cnt_row["cnt"]) if cnt_row else 0,
            )

    def get_snapshot(self, epoch: int) -> EpochSnapshotRecord:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT epoch, buffer_slot, config_hash, state_digest, cars_json, revokes_json, operator, note, created_ts
                FROM epoch_snapshots WHERE epoch = ?
                """,
                (int(epoch),),
            ).fetchone()
            if row is None:
                raise EpochSnapshotMissingError(f"Snapshot for epoch {epoch} does not exist")
            return EpochSnapshotRecord(
                epoch=int(row["epoch"]),
                buffer_slot=str(row["buffer_slot"]),
                config_hash=str(row["config_hash"]),
                state_digest=str(row["state_digest"]),
                cars_payload=json.loads(str(row["cars_json"])),
                revokes_payload=json.loads(str(row["revokes_json"])),
                operator=str(row["operator"]),
                note=str(row["note"]),
                created_ts=int(row["created_ts"]),
            )

    def commit_publish(
        self,
        expected_epoch: int,
        config_hash: str,
        state_digest: str,
        cars_payload: list[dict[str, Any]],
        revokes_payload: list[dict[str, Any]],
        operator: str = "scheduler",
        note: str = "publish",
        created_ts: int | None = None,
    ) -> tuple[int, str]:
        ts = int(time.time()) if created_ts is None else int(created_ts)
        cars_json = json.dumps(cars_payload, sort_keys=True, ensure_ascii=False)
        revokes_json = json.dumps(revokes_payload, sort_keys=True, ensure_ascii=False)
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("BEGIN IMMEDIATE;")
            try:
                row = cur.execute(
                    "SELECT current_epoch, active_buffer FROM epoch_control WHERE id = 1"
                ).fetchone()
                if row is None:
                    raise KilnEpochDbError("epoch_control row missing")
                current_epoch = int(row["current_epoch"])
                if current_epoch != expected_epoch:
                    raise StaleEpochConflictError(
                        f"Stale publish rejected: expected_epoch={expected_epoch}, current_epoch={current_epoch}"
                    )
                new_epoch = current_epoch + 1
                next_buffer = "slot_b" if str(row["active_buffer"]) == "slot_a" else "slot_a"
                cur.execute(
                    """
                    INSERT INTO epoch_snapshots
                    (epoch, buffer_slot, config_hash, state_digest, cars_json, revokes_json, operator, note, created_ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_epoch,
                        next_buffer,
                        config_hash,
                        state_digest,
                        cars_json,
                        revokes_json,
                        operator,
                        note,
                        ts,
                    ),
                )
                cur.execute(
                    """
                    UPDATE epoch_control
                    SET current_epoch = ?, active_buffer = ?, active_config_hash = ?, updated_ts = ?
                    WHERE id = 1
                    """,
                    (new_epoch, next_buffer, config_hash, ts),
                )
                cur.execute("COMMIT;")
                return new_epoch, next_buffer
            except Exception:
                cur.execute("ROLLBACK;")
                raise
            finally:
                cur.close()

    def commit_rollback(
        self,
        expected_epoch: int,
        target_epoch: int,
        new_config_hash: str,
        reason: str = "batts_spall_rollback",
        operator: str = "scheduler",
        created_ts: int | None = None,
    ) -> tuple[int, str, EpochSnapshotRecord]:
        ts = int(time.time()) if created_ts is None else int(created_ts)
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("BEGIN IMMEDIATE;")
            try:
                row = cur.execute(
                    "SELECT current_epoch, active_buffer FROM epoch_control WHERE id = 1"
                ).fetchone()
                if row is None:
                    raise KilnEpochDbError("epoch_control row missing")
                current_epoch = int(row["current_epoch"])
                if current_epoch != expected_epoch:
                    raise StaleEpochConflictError(
                        f"Stale rollback rejected: expected_epoch={expected_epoch}, current_epoch={current_epoch}"
                    )
                snap = cur.execute(
                    """
                    SELECT epoch, buffer_slot, config_hash, state_digest, cars_json, revokes_json, operator, note, created_ts
                    FROM epoch_snapshots WHERE epoch = ?
                    """,
                    (int(target_epoch),),
                ).fetchone()
                if snap is None:
                    raise EpochSnapshotMissingError(f"Target rollback epoch {target_epoch} not found")
                new_epoch = current_epoch + 1
                next_buffer = "slot_b" if str(row["active_buffer"]) == "slot_a" else "slot_a"
                cur.execute(
                    """
                    INSERT INTO epoch_snapshots
                    (epoch, buffer_slot, config_hash, state_digest, cars_json, revokes_json, operator, note, created_ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_epoch,
                        next_buffer,
                        new_config_hash,
                        str(snap["state_digest"]),
                        str(snap["cars_json"]),
                        str(snap["revokes_json"]),
                        operator,
                        f"rollback_to_{target_epoch}:{reason}",
                        ts,
                    ),
                )
                cur.execute(
                    """
                    UPDATE epoch_control
                    SET current_epoch = ?, active_buffer = ?, active_config_hash = ?, updated_ts = ?
                    WHERE id = 1
                    """,
                    (new_epoch, next_buffer, new_config_hash, ts),
                )
                cur.execute("COMMIT;")
                restored = EpochSnapshotRecord(
                    epoch=new_epoch,
                    buffer_slot=next_buffer,
                    config_hash=new_config_hash,
                    state_digest=str(snap["state_digest"]),
                    cars_payload=json.loads(str(snap["cars_json"])),
                    revokes_payload=json.loads(str(snap["revokes_json"])),
                    operator=operator,
                    note=f"rollback_to_{target_epoch}:{reason}",
                    created_ts=ts,
                )
                return new_epoch, next_buffer, restored
            except Exception:
                cur.execute("ROLLBACK;")
                raise
            finally:
                cur.close()

    def save_audit_entry(self, entry_dict: dict[str, Any]) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("BEGIN IMMEDIATE;")
            try:
                cur.execute(
                    """
                    INSERT OR REPLACE INTO audit_ledger
                    (seq, event_type, epoch, config_hash, payload_digest, prev_hash, entry_hash, created_ts, summary_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(entry_dict["seq"]),
                        str(entry_dict["event_type"]),
                        int(entry_dict["epoch"]),
                        str(entry_dict["config_hash"]),
                        str(entry_dict["payload_digest"]),
                        str(entry_dict["prev_hash"]),
                        str(entry_dict["entry_hash"]),
                        int(entry_dict["created_ts"]),
                        json.dumps(entry_dict.get("summary") or {}, sort_keys=True, ensure_ascii=False),
                    ),
                )
                cur.execute("COMMIT;")
            except Exception:
                cur.execute("ROLLBACK;")
                raise
            finally:
                cur.close()

    def load_audit_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT seq, event_type, epoch, config_hash, payload_digest, prev_hash, entry_hash, created_ts, summary_json
                FROM audit_ledger ORDER BY seq ASC
                """
            ).fetchall()
            return [
                {
                    "seq": int(r["seq"]),
                    "event_type": str(r["event_type"]),
                    "epoch": int(r["epoch"]),
                    "config_hash": str(r["config_hash"]),
                    "payload_digest": str(r["payload_digest"]),
                    "prev_hash": str(r["prev_hash"]),
                    "entry_hash": str(r["entry_hash"]),
                    "created_ts": int(r["created_ts"]),
                    "summary": json.loads(str(r["summary_json"])),
                }
                for r in rows
            ]
