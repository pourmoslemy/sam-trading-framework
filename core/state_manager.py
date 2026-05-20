from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Iterator

from core.state_schema import ShogunSnapshot, ShinobiSnapshot

try:
    from monitoring.runtime import runtime as monitoring_runtime
except Exception:
    monitoring_runtime = None


class StateManager:
    """SQLite-backed durable state store for engine snapshots."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._conn = sqlite3.connect(
            db_path,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self.atomic_transaction():
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    engine TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY(engine)
                )
                """
            )

    @contextmanager
    def atomic_transaction(self) -> Iterator[None]:
        with self._lock:
            cursor = self._conn.cursor()
            try:
                cursor.execute("BEGIN IMMEDIATE")
                yield
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                cursor.close()

    async def snapshot_shogun(self, state: ShogunSnapshot) -> None:
        try:
            await asyncio.to_thread(self._snapshot_sync, "shogun", state.to_payload())
            if monitoring_runtime is not None:
                await monitoring_runtime.metrics.inc("snapshot_successes")
        except Exception:
            if monitoring_runtime is not None:
                await monitoring_runtime.metrics.inc("snapshot_failures")
            raise

    async def snapshot_shinobi(self, state: ShinobiSnapshot) -> None:
        try:
            await asyncio.to_thread(self._snapshot_sync, "shinobi", state.to_payload())
            if monitoring_runtime is not None:
                await monitoring_runtime.metrics.inc("snapshot_successes")
        except Exception:
            if monitoring_runtime is not None:
                await monitoring_runtime.metrics.inc("snapshot_failures")
            raise

    async def restore_shogun(self) -> ShogunSnapshot | None:
        payload = await asyncio.to_thread(self._restore_sync, "shogun")
        if payload is None:
            return None
        return ShogunSnapshot.from_payload(payload)

    async def restore_shinobi(self) -> ShinobiSnapshot | None:
        payload = await asyncio.to_thread(self._restore_sync, "shinobi")
        if payload is None:
            return None
        return ShinobiSnapshot.from_payload(payload)

    def _snapshot_sync(self, engine: str, payload: dict) -> None:
        encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        ts = str(payload.get("timestamp", ""))
        with self.atomic_transaction():
            self._conn.execute(
                """
                INSERT INTO snapshots(engine, ts, payload)
                VALUES (?, ?, ?)
                ON CONFLICT(engine) DO UPDATE SET
                    ts=excluded.ts,
                    payload=excluded.payload
                """,
                (engine, ts, encoded),
            )

    def _restore_sync(self, engine: str) -> dict | None:
        row = self._conn.execute(
            "SELECT payload FROM snapshots WHERE engine = ?",
            (engine,),
        ).fetchone()
        if row is None:
            return None
        return json.loads(row[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()
