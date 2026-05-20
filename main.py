from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI
from fastapi.responses import JSONResponse
import uvicorn

from adapters.adapter_manager import AdapterManager
from core.event_bus import EventBus
from core.state_manager import StateManager

logger = logging.getLogger("sam.main")


@dataclass(slots=True)
class RuntimeContext:
    env: str
    config: dict[str, Any]
    bus: EventBus
    state_manager: StateManager
    adapter_manager: AdapterManager


def _load_dotenv_if_present() -> None:
    dotenv = Path(".env")
    if not dotenv.exists():
        return
    for line in dotenv.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _load_yaml(path: str) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _env_override(config: dict[str, Any]) -> dict[str, Any]:
    overridden = dict(config)
    env_level = os.getenv("SAM_LOG_LEVEL")
    if env_level:
        overridden.setdefault("app", {})["log_level"] = env_level
    return overridden


def _redact(v: str) -> str:
    if len(v) <= 4:
        return "***"
    return f"{v[:2]}***{v[-2:]}"


def _validate_required_secrets(env_name: str, config: dict[str, Any]) -> None:
    required_exchanges = config.get("exchanges", {}).get("required_enabled", [])
    missing: list[str] = []
    for ex in required_exchanges:
        key = f"SAM_{str(ex).upper()}_API_KEY"
        sec = f"SAM_{str(ex).upper()}_API_SECRET"
        if not os.getenv(key):
            missing.append(key)
        if not os.getenv(sec):
            missing.append(sec)
    if missing:
        raise RuntimeError(f"Missing required secrets for env={env_name}: {missing}")


def load_runtime_config() -> tuple[str, dict[str, Any]]:
    _load_dotenv_if_present()
    env_name = os.getenv("SAM_ENV", "dev").lower()
    base = _load_yaml("configs/system_config.yaml") if Path("configs/system_config.yaml").exists() else {}
    env_path = f"configs/env/{env_name}.yaml"
    if not Path(env_path).exists():
        raise RuntimeError(f"Environment config not found: {env_path}")
    env_cfg = _load_yaml(env_path)
    merged = _deep_merge(base, env_cfg)
    merged = _env_override(merged)

    logger.info("config_source file=%s", env_path)
    logger.info("config_source env=SAM_ENV value=%s", env_name)
    if os.getenv("SAM_LOG_LEVEL"):
        logger.info("config_source env=SAM_LOG_LEVEL value=%s", os.getenv("SAM_LOG_LEVEL"))

    _validate_required_secrets(env_name, merged)
    return env_name, merged


def build_health_app(ctx: RuntimeContext) -> FastAPI:
    app = FastAPI(title="SAM Health")

    @app.get("/health")
    async def health() -> JSONResponse:
        health = ctx.adapter_manager.get_health_status()
        return JSONResponse({"status": "ok", "env": ctx.env, "adapters": health})

    return app


async def start_health_server(app: FastAPI, host: str, port: int) -> uvicorn.Server:
    config = uvicorn.Config(app=app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    asyncio.create_task(server.serve())
    return server


async def graceful_shutdown(ctx: RuntimeContext, health_server: uvicorn.Server | None) -> None:
    logger.info("shutdown_start")
    with suppress(Exception):
        await ctx.adapter_manager.stop_all()
    with suppress(Exception):
        snap = await ctx.state_manager.restore_shinobi()
        if snap is not None:
            await ctx.state_manager.snapshot_shinobi(snap)
    with suppress(Exception):
        ctx.state_manager.close()
    if health_server is not None:
        health_server.should_exit = True
    logger.info("shutdown_complete")


async def async_main(validate_only: bool = False) -> int:
    logging.basicConfig(level=os.getenv("SAM_LOG_LEVEL", "INFO"), format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    env_name, config = load_runtime_config()
    bus = EventBus()
    state_manager = StateManager("data/state/runtime_state.db")
    adapter_manager = AdapterManager(event_bus=bus)
    adapter_manager.load_from_config(config.get("exchanges", {}).get("config_path", "configs/exchanges.yaml"))

    if validate_only:
        logger.info("validate_only_ok env=%s adapters=%d", env_name, adapter_manager.adapter_count)
        state_manager.close()
        return 0

    ctx = RuntimeContext(
        env=env_name,
        config=config,
        bus=bus,
        state_manager=state_manager,
        adapter_manager=adapter_manager,
    )

    health_cfg = config.get("health", {})
    health_app = build_health_app(ctx)
    health_server = await start_health_server(health_app, host=str(health_cfg.get("host", "0.0.0.0")), port=int(health_cfg.get("port", 8090)))

    stop_event = asyncio.Event()

    def _handle_signal(signame: str) -> None:
        logger.info("signal_received=%s", signame)
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, _handle_signal, sig.name)

    await adapter_manager.start_all()
    await stop_event.wait()
    await graceful_shutdown(ctx, health_server)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="SAM runtime")
    parser.add_argument("--validate-only", action="store_true", help="Validate env/config/secrets and exit")
    args = parser.parse_args()
    rc = asyncio.run(async_main(validate_only=args.validate_only))
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
