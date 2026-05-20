from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from models.types import OrderSide


@dataclass(slots=True)
class TradeRecord:
    timestamp: float
    symbol: str
    side: OrderSide
    quantity: float
    fill_price: float
    expected_price: float
    slippage_bps: float
    fee_paid: float
    realized_pnl: float
    metadata: dict[str, Any]


class TradeJournal:
    """SQLite-backed append-only journal for simulated paper fills."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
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

    async def append(self, record: TradeRecord) -> int:
        return await asyncio.to_thread(self._append_sync, record)

    async def list_trades(self, limit: int = 1000) -> list[TradeRecord]:
        return await asyncio.to_thread(self._list_trades_sync, limit)

    async def realized_pnl(self, symbol: str | None = None) -> float:
        return await asyncio.to_thread(self._realized_pnl_sync, symbol)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    fill_price REAL NOT NULL,
                    expected_price REAL NOT NULL,
                    slippage_bps REAL NOT NULL,
                    fee_paid REAL NOT NULL,
                    realized_pnl REAL NOT NULL,
                    metadata TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_paper_trades_ts ON paper_trades(timestamp)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_paper_trades_symbol ON paper_trades(symbol)"
            )

    def _append_sync(self, record: TradeRecord) -> int:
        payload = json.dumps(record.metadata, separators=(",", ":"), sort_keys=True)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO paper_trades(
                    timestamp, symbol, side, quantity, fill_price, expected_price,
                    slippage_bps, fee_paid, realized_pnl, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    float(record.timestamp),
                    record.symbol,
                    record.side.value,
                    float(record.quantity),
                    float(record.fill_price),
                    float(record.expected_price),
                    float(record.slippage_bps),
                    float(record.fee_paid),
                    float(record.realized_pnl),
                    payload,
                ),
            )
            return int(cur.lastrowid)

    def _list_trades_sync(self, limit: int) -> list[TradeRecord]:
        capped = max(1, min(limit, 10_000))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT timestamp, symbol, side, quantity, fill_price, expected_price,
                       slippage_bps, fee_paid, realized_pnl, metadata
                FROM paper_trades
                ORDER BY id DESC
                LIMIT ?
                """,
                (capped,),
            ).fetchall()

        result: list[TradeRecord] = []
        for row in rows:
            result.append(
                TradeRecord(
                    timestamp=float(row[0]),
                    symbol=str(row[1]),
                    side=OrderSide(str(row[2])),
                    quantity=float(row[3]),
                    fill_price=float(row[4]),
                    expected_price=float(row[5]),
                    slippage_bps=float(row[6]),
                    fee_paid=float(row[7]),
                    realized_pnl=float(row[8]),
                    metadata=json.loads(row[9]),
                )
            )
        return result

    def _realized_pnl_sync(self, symbol: str | None) -> float:
        with self._lock:
            if symbol is None:
                row = self._conn.execute("SELECT COALESCE(SUM(realized_pnl), 0.0) FROM paper_trades").fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COALESCE(SUM(realized_pnl), 0.0) FROM paper_trades WHERE symbol = ?",
                    (symbol,),
                ).fetchone()
        return float(row[0] if row else 0.0)
