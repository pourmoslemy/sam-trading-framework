from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from fastapi import FastAPI
from fastapi.responses import JSONResponse


class HealthProvider(Protocol):
    async def check_all(self) -> Any: ...

    async def diagnostics(self) -> dict[str, Any]: ...


class PerformanceProvider(Protocol):
    async def get_latest_snapshot(self) -> Any: ...


class RiskProvider(Protocol):
    async def state(self) -> dict[str, Any]: ...


class TradeProvider(Protocol):
    async def list_trades(self, limit: int = 100) -> list[Any]: ...


@dataclass(slots=True)
class DashboardContext:
    health_provider: Any
    performance_provider: Any
    risk_provider: Any
    trade_provider: Any


def create_app(ctx: DashboardContext) -> FastAPI:
    app = FastAPI(title="SAM Stability Dashboard")

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({"status": str(await ctx.health_provider.check_all())})

    @app.get("/performance")
    async def performance() -> JSONResponse:
        snap = await ctx.performance_provider.get_latest_snapshot()
        if snap is None:
            return JSONResponse({"snapshot": None})
        return JSONResponse(
            {
                "timestamp": snap.timestamp.isoformat(),
                "equity": str(snap.equity),
                "cumulative_pnl": str(snap.cumulative_pnl),
                "sharpe_7d": str(snap.sharpe_7d),
                "sharpe_30d": str(snap.sharpe_30d),
                "max_drawdown_pct": str(snap.max_drawdown_pct),
                "current_drawdown_pct": str(snap.current_drawdown_pct),
                "win_rate": str(snap.win_rate),
                "profit_factor": str(snap.profit_factor),
                "trade_count": snap.trade_count,
            }
        )

    @app.get("/equity-curve")
    async def equity_curve() -> JSONResponse:
        snap = await ctx.performance_provider.get_latest_snapshot()
        if snap is None:
            return JSONResponse({"points": []})
        return JSONResponse({"points": [{"timestamp": snap.timestamp.isoformat(), "equity": str(snap.equity)}]})

    @app.get("/trades")
    async def trades(limit: int = 100) -> JSONResponse:
        rows = await ctx.trade_provider.list_trades(limit=limit)
        out = [
            {
                "timestamp": r.timestamp,
                "symbol": r.symbol,
                "side": r.side.value,
                "quantity": r.quantity,
                "fill_price": r.fill_price,
                "realized_pnl": r.realized_pnl,
            }
            for r in rows
        ]
        return JSONResponse({"trades": out})

    @app.get("/risk")
    async def risk() -> JSONResponse:
        return JSONResponse(await ctx.risk_provider.state())

    @app.get("/diagnostics")
    async def diagnostics() -> JSONResponse:
        return JSONResponse(await ctx.health_provider.diagnostics())

    return app
