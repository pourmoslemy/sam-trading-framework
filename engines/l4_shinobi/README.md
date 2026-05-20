# L4 SHINOBI Execution Engine

L4 SHINOBI converts `ExecutionIntentEvent` from L3 SHOGUN into executable child orders.

## Pipeline

`ExecutionIntentEvent`
→ `IntentValidator`
→ `Order Slicer` (TWAP/VWAP/Iceberg)
→ `SmartOrderRouter`
→ `Order Submitter` (retry/backoff)
→ `FillTracker`
→ analytics + events (`ExecutionReportEvent`, `OrderCompletedEvent`, `ExecutionFailureEvent`, `IntentRejectedEvent`)

## Design Notes

- Exchange-agnostic core through adapter protocols.
- Event-driven orchestration through `EventBus`.
- Deterministic pure math components for slippage and slicing.
- Child-order fill aggregation computes VWAP and shortfall.

## Core Formulas

- Temporary impact: `impact = eta * (Q / ADV)`
- Spread cost: `spread_cost = spread_bps / 2`
- Expected slippage: `impact_bps + spread_cost`
- VWAP: `sum(price_i * qty_i) / sum(qty_i)`

## Event Topics

- Input: `execution_intent`
- Output: `execution_report`, `order_completed`, `execution_failure`, `intent_rejected`
