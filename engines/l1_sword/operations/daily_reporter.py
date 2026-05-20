from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from engines.l1_sword.analytics.performance_tracker import PerformanceSnapshot


@dataclass(slots=True)
class DailyReporter:
    output_dir: str = "reports"

    async def generate(
        self,
        *,
        timestamp: datetime,
        performance: PerformanceSnapshot,
        risk_blocks: int,
        halt_events: int,
        avg_slippage_bps: float,
        avg_latency_ms: float,
        uptime_seconds: int,
    ) -> tuple[Path, Path]:
        ts = timestamp.astimezone(UTC)
        day = ts.strftime("%Y%m%d")
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)

        payload: dict[str, Any] = {
            "date": day,
            "daily_pnl": str(performance.cumulative_pnl),
            "cumulative_pnl": str(performance.cumulative_pnl),
            "daily_return_pct": str(performance.current_drawdown_pct * 100),
            "trades_count": performance.trade_count,
            "win_rate": str(performance.win_rate),
            "max_drawdown_pct": str(performance.max_drawdown_pct * 100),
            "risk_blocks_count": risk_blocks,
            "halt_events_count": halt_events,
            "avg_slippage_bps": avg_slippage_bps,
            "avg_latency_ms": avg_latency_ms,
            "uptime_seconds": uptime_seconds,
        }

        json_path = Path(self.output_dir) / f"daily_{day}.json"
        md_path = Path(self.output_dir) / f"daily_{day}.md"

        json_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")

        md = [
            f"# Daily Report {day}",
            "",
            f"- Daily PnL: {payload['daily_pnl']}",
            f"- Cumulative PnL: {payload['cumulative_pnl']}",
            f"- Daily return %: {payload['daily_return_pct']}",
            f"- Trades count: {payload['trades_count']}",
            f"- Win rate: {payload['win_rate']}",
            f"- Max DD %: {payload['max_drawdown_pct']}",
            f"- Risk blocks: {payload['risk_blocks_count']}",
            f"- Halt events: {payload['halt_events_count']}",
            f"- Avg slippage (bps): {payload['avg_slippage_bps']}",
            f"- Avg latency (ms): {payload['avg_latency_ms']}",
            f"- Uptime (sec): {payload['uptime_seconds']}",
        ]
        md_path.write_text("\n".join(md) + "\n", encoding="utf-8")
        return json_path, md_path
