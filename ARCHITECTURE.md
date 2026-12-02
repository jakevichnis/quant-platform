# Architecture (living doc, update after every piece)

## Big picture

```mermaid
flowchart LR
    IB[(IBKR TWS<br/>paper, port 7497)] --> DI[Data Ingestion<br/>:50051]
    DI -- "MarketDataUpdate stream" --> SG[Signal Generation<br/>:50052]
    SG -- "PositionIntent stream" --> RK[Risk]
    RK -- "approved orders" --> EX[Execution]
    EX --> IB
    IB -. "positions" .-> RC[Reconciliation]
    EX -. "our records" .-> RC
    BT[Backtester] -. "replays history through" .-> SG
```

Solid arrows are live data. Dotted arrows are checks and offline work.

## Services

| Service | Job | Status |
|---|---|---|
| Data Ingestion | Owns the IBKR connection; serves a snapshot, then ticks | Built (fake ticks; live data blocked) |
| Signal Generation | Turns ticks into two-leg PositionIntents (pairs strategy) | Built (step 24) |
| Risk | Sizes trades, enforces limits, can veto | Not started |
| Execution | Places orders, tracks state | Not started |
| Reconciliation | Compares our positions with IBKR's | Not started |
| Backtester | Replays history, deflated Sharpe gate | Not started |
| Monitoring | Logs and alerts across services | Shared logger only |

## Contracts (the `.proto` files)

- `data_ingestion.proto`: `Subscribe(SubscribeRequest) -> stream MarketDataUpdate` (snapshot first, then single ticks)
- `signal_generation.proto`: `StreamIntents(StreamRequest) -> stream PositionIntent`
- `risk.proto`, `execution.proto`, `reconciliation.proto`, `common.proto` (written, not wired yet)

## One trade through the system (KO and PEP)

1. Data Ingestion sends ticks for KO and PEP.
2. `PairsStrategy.on_tick` records one price row each time both symbols have updated.
3. Once it has 60 rows: hedge ratio, spread, z-score, cointegration check.
4. `decide()` says OPEN_SHORT_SPREAD, OPEN_LONG_SPREAD, CLOSE or HOLD.
5. Two PositionIntents go out (one per leg) sharing a `trade_id`.
6. Later (not built yet): Risk sizes them, Execution places them, Reconciliation checks them.

## Design decisions

- Strategies only say what they want. They never size or place trades.
- The cointegration check gates opening a trade, never closing one.
- Servicers take their dependencies as arguments (tick source, strategy factory), so tests can inject fakes.
- Each StreamIntents caller gets its own strategy instance and state.
- C++ only after profiling shows a real bottleneck.

## Known weak spots (teardown targets)

- Cointegration is checked on a window that includes the newest tick, so a spike can fail the check. Better: test on prior history, or only periodically.
- No stop-loss or time-stop yet.
- `zscore` has no tolerance for near-zero std (floating-point noise can fake a big z).
- `check_pair` runs on every tick (slow when live).
- Live market data returns nothing through the API; everything runs on fake ticks.
- Generated gRPC stubs use bare imports, so servers patch `sys.path`.

## Run and test

```powershell
python -m pytest -v                                   # all tests, from repo root
python -m services.data_ingestion.server              # Data Ingestion on :50051
python -m services.signal_generation.server           # Signal Generation on :50052
```