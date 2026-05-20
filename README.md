# SAM Trading Framework

SAM is a modular, event-driven trading infrastructure for research, execution, and systems experimentation. The public release preserves the engine and exchange layers while excluding proprietary strategy logic and any sensitive local artifacts.

## 1. Project Vision

The goal of SAM is to separate market data ingestion, signal generation, portfolio construction, and execution into explicit layers with narrow contracts. This structure is useful when research code must evolve without collapsing into a monolith:

- exchange abstraction reduces venue-specific coupling
- modular strategy design enables controlled experimentation
- risk isolation limits propagation of bad decisions
- layered execution supports operational scaling and substitution

The repository is organized as a research-grade pipeline rather than a single trading script. Each stage communicates through typed events and explicit runtime boundaries.

## 2. Key Features

- Modular trading engine: layered L1-L4 architecture with clear responsibilities.
- Exchange-agnostic adapters: venue-specific APIs are isolated behind a common adapter interface.
- Event-driven design: asynchronous `EventBus` routing decouples producers and consumers.
- Risk management layer: portfolio and execution controls are separated from alpha generation.
- Execution slicing: TWAP, VWAP, and iceberg slicers are included in the public execution layer.
- Durable state snapshots: engine state can be persisted and restored via SQLite-backed snapshots.
- Environment-based configuration: runtime settings and secrets are externalized.
- Secure public release: proprietary strategies and local artifacts are excluded.

## 3. System Architecture

```mermaid
flowchart TD
    MD[Market Data Feeds] --> AM[AdapterManager]
    AM --> EB[EventBus]

    EB --> L1[L1 SWORD\nmicrostructure and signal layer]
    L1 --> EB

    EB --> L2[L2 RADAR\nregime and decision layer]
    L2 --> EB

    EB --> L3[L3 SHOGUN\nportfolio and risk allocation]
    L3 --> EB

    EB --> L4[L4 SHINOBI\nexecution orchestration]
    L4 --> EX[Exchange Adapters]

    EX --> VENUES[Venues\nBinance / Coinbase / Kraken / Bybit / OKX / Nobitex / Wallex]

    L3 --> SM[StateManager\nSQLite snapshots]
    L4 --> SM
    MAIN[main.py] --> AM
    MAIN --> HEALTH[FastAPI /health]
```

The architecture follows a staged dataflow:

- adapters normalize exchange feeds into canonical events
- the event bus distributes those events without tightly coupling components
- L1 consumes market microstructure and emits signals
- L2 transforms signals into regime and decision context
- L3 applies portfolio construction and risk gating
- L4 converts execution intents into sliced child orders and routed submissions

## 4. Repository Structure

```text
sam_public_release/
  adapters/          exchange adapters and adapter manager
  config/            environment-backed settings
  configs/           YAML runtime profiles and venue configuration
  core/              event bus, base engine, state, rate limiting, logging
  engines/           L1-L4 engine implementations
  strategies/        public example strategy only
  utils/             shared utilities
  main.py            runtime entrypoint
  requirements.txt   Python dependencies
```

- `core/`: foundational runtime primitives, including `EventBus`, `BaseEngine`, `StateManager`, and config helpers.
- `adapters/`: exchange abstraction layer and dynamic adapter loading.
- `engines/l1_sword/`: microstructure computation and signal emission.
- `engines/l2_radar/`: decision/regime layer.
- `engines/l3_shogun/`: portfolio allocation and risk gating.
- `engines/l4_shinobi/`: execution routing, order slicing, slippage modeling, and fill tracking.
- `strategies/examples/`: a public non-production template strategy.
- `config/`: env-backed runtime settings for sanitized public use.
- `configs/`: YAML configuration for exchanges, risk, monitoring, and runtime profiles.

## 5. Execution Flow

Runtime pipeline:

Market Data -> AdapterManager -> EventBus -> L1 Signal Layer -> L2 Decision Layer -> L3 Risk/Portfolio -> L4 Execution -> Exchange

```mermaid
sequenceDiagram
    participant Main
    participant AdapterManager
    participant Adapter
    participant EventBus
    participant L1 as L1 SWORD
    participant L2 as L2 RADAR
    participant L3 as L3 SHOGUN
    participant L4 as L4 SHINOBI
    participant Venue as Exchange

    Main->>AdapterManager: load_from_config()
    Main->>AdapterManager: start_all()
    Adapter->>EventBus: publish(orderbook/trade/ticker)
    EventBus->>L1: market events
    L1->>EventBus: SignalEvent / L1StateEvent
    EventBus->>L2: SignalEvent
    L2->>EventBus: DecisionEvent
    EventBus->>L3: DecisionEvent
    L3->>EventBus: ExecutionIntentEvent
    EventBus->>L4: ExecutionIntentEvent
    L4->>Venue: submit_order()
    Venue-->>L4: fills / execution reports
```

## 6. Example Strategy

Public strategy code is intentionally minimal and non-proprietary:

```python
class ExampleMovingAverageCrossoverStrategy:
    def on_market_data(self, closes):
        short_ma = sum(closes[-5:]) / 5
        long_ma = sum(closes[-20:]) / 20
        if short_ma > long_ma:
            return {"side": "buy", "confidence": 0.55}
        if short_ma < long_ma:
            return {"side": "sell", "confidence": 0.55}
        return None
```

Integration pattern:

```python
signal = strategy.on_market_data(closes)
if signal:
    await bus.publish(
        EventType.SIGNAL,
        SignalEvent(
            symbol="BTC/USDT",
            side=signal["side"],
            strength=signal["confidence"],
            reason="example_ma_crossover",
        ),
    )
```

The public release keeps this pattern deliberately simple so proprietary logic can be injected later without altering the engine contracts.

## 7. Configuration

SAM externalizes secrets and environment-specific settings:

```text
BINANCE_API_KEY=
BINANCE_SECRET=
REDIS_URL=
```

The release includes:

- `.env.example` for local bootstrap
- `config/settings.py` for env-backed settings
- `configs/*.yaml` for runtime profiles, exchanges, risk, and execution parameters

Secrets are kept out of source control so that configuration can vary by environment without modifying the codebase.

## 8. Installation

```bash
git clone <repository-url>
cd sam_public_release
pip install -r requirements.txt
cp .env.example .env
python main.py
```

Validation mode:

```bash
python main.py --validate-only
```

## 9. Design Principles

- Modularity: each layer has a bounded responsibility and a stable interface.
- Separation of concerns: data acquisition, decisioning, risk, and execution are not fused together.
- Security-first design: credentials are externalized and the public release excludes sensitive assets.
- Extensibility for research: new strategies and adapters can be added without reworking the runtime core.
- Reproducibility: YAML config, snapshot storage, and explicit startup paths support controlled experiments.

These choices reflect a systems architecture intended for iterative research, not a one-off trading script.

## 10. Research Potential

The framework can support:

- algorithmic trading research across multiple venues
- reinforcement learning agents that consume structured events
- market microstructure experiments on order book and trade flow dynamics
- multi-exchange routing and arbitrage studies
- execution-quality analysis with slicers, slippage modeling, and fill tracking

## 11. Security Model

- Secrets are loaded from environment variables, not committed files.
- The public release is sanitized to exclude proprietary strategies.
- Local artifacts, logs, caches, datasets, and private state are intentionally omitted.
- Exchange credentials are validated at runtime rather than embedded in code.

## 12. Roadmap

- formal backtesting engine
- simulation environment with richer fill and latency models
- strategy benchmarking harness
- distributed execution support
- deeper observability and experiment tracking

## 13. Contribution

Contributions from researchers, quant developers, and infrastructure engineers are welcome. Useful additions include:

- new adapters for additional venues
- reproducible experiments and benchmarks
- execution and risk improvements
- documentation that clarifies assumptions and invariants

Please preserve modular boundaries and avoid embedding secrets or proprietary logic in pull requests.

## 14. Disclaimer

This software is provided for research and infrastructure demonstration only. Proprietary trading strategies are not included. Nothing in this repository constitutes financial advice.

## License

MIT
