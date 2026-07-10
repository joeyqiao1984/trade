# Live Trading Runbook

This document describes how the strategy should run in practice.

It is a runbook for a future signal engine / execution system.

## 1. Operating Principle

Do not manually stare at charts.

The system should poll data, classify the market regime, choose the strategy, size positions, and output an action:

```text
BUY / SELL / HOLD / CASH
```

Core hierarchy:

```text
Daily bars decide regime.
15m bars execute entries and tactical rules.
Portfolio logic decides which symbols deserve capital.
Risk manager can veto any trade.
```

## 2. Polling Schedule

| Data | Frequency | Purpose |
|---|---:|---|
| Daily bars | Once after US regular-session close | Regime classification and strategy switching |
| 15m bars | Every 15 minutes | Entry trigger, tactical stop, intraday campaign handling |
| Funding rates | Every 8 hours | Carry cost and position-cost control |
| Account balances | Every 1-5 minutes | Exposure, margin, reconciliation |
| Open positions | Every 1-5 minutes | Position validation and stop/exit safety |
| Open orders | Every 1-5 minutes | Detect stale or failed orders |
| Execution fills | Every 1-5 minutes | Update trade records |

## 3. Daily Close Workflow

Run after the US regular session closes.

For each symbol:

1. Load latest daily bar.
2. Update EMA20, EMA50, ATR14.
3. Calculate:
   - ATR / close
   - distance from EMA20
   - 10-day return
   - 20-day return
   - whether close is above EMA20 / EMA50
   - whether EMA20 is rising
   - whether close is near 20-day high
4. Generate:
   - trend score
   - volatility score
   - mode: `trend`, `intraday`, `watch`, or `cash`
5. Update each existing position:
   - below-EMA20 count
   - peak close
   - profit drawdown
   - funding burden
6. Decide next-day portfolio target.

Daily output example:

```text
date: 2026-05-01

MU:
  mode: trend
  trend_score: 70
  volatility_score: 0
  target_weight: 75%
  current_weight: 0%
  action: BUY
  reason: clean trend entry, strongest leader

MRVL:
  mode: watch
  action: CASH
  reason: not yet clean enough

NBIS:
  mode: cash
  action: CASH
  reason: ATR too high
```

## 4. Intraday 15m Workflow

Run every 15 minutes.

For each symbol:

1. Pull latest 15m Gate futures bar.
2. Validate timestamp continuity.
3. Validate OHLC values are sane.
4. Check current daily mode.

If mode is `trend`:

- Only execute approved trend-reclaim entry.
- Do not take small 15m profits.
- Do not add aggressively.
- Monitor hard stop.
- Final exit mostly depends on daily close rules.

If mode is `intraday`:

- Use 15m campaign logic.
- Smaller size.
- Take partial profit at 1R.
- Allow limited add-ons only if floating profit covers risk.
- Exit quickly on failed breakout or campaign floor stop.

If mode is `watch`:

- No new position.
- Existing positions may be held if not damaged.

If mode is `cash`:

- No new position.
- Existing positions should be exited if exit conditions are met.

## 5. Strategy Selection

Use the mode selected by the daily workflow.

```text
if mode == trend:
    use Trend Reclaim Strategy

elif mode == intraday:
    use 15m Campaign Strategy with reduced size

elif mode == watch:
    do not open new position

elif mode == cash:
    no new position; exit damaged positions
```

Do not switch from trend strategy to intraday strategy during the same trading day just because of one 15m bar.

Daily mode changes take effect on the next trading day.

## 6. Portfolio Selection

Capital is limited, so strategy signals are only candidates.

The portfolio layer decides whether to allocate capital.

Flow:

```text
1. Remove symbols in cash mode.
2. Remove symbols with excessive ATR / price.
3. Remove symbols with excessive funding cost.
4. Rank remaining symbols by trend_score - 0.5 * volatility_score.
5. Keep existing core winners unless real exit conditions appear.
6. Buy only clean new candidates.
7. Hold cash if no symbol is attractive.
```

Optimized portfolio behavior:

- First clean leader may receive 75%.
- Second clean name may receive 20%.
- Avoid holding more than 3 symbols.
- Do not rotate just because a new symbol is slightly higher ranked.
- New symbol should be meaningfully better or fill unused cash.

## 7. Position Sizing

Suggested sizing by regime:

| Regime | Position size |
|---|---:|
| Clean early trend | 70%-90% |
| Middle trend | 50%-70% |
| High-volatility / late-stage | 20%-40% |
| Watch | 0%-20% |
| Cash / broken trend | 0% |

Sizing can be reduced when:

- ATR / price rises.
- Funding cost rises.
- Portfolio drawdown increases.
- Signal quality weakens.
- Liquidity is poor.

## 8. Exit Rules

Existing positions should not be sold just because they are overheated.

Overheated means:

```text
do not add
do not open new position
```

Sell when trend damage appears:

- Two daily closes below EMA20.
- Close below EMA50.
- Large profit drawdown after meaningful unrealized gain.
- Hard stop hit.
- Risk manager veto.

## 9. Risk Manager

The risk manager can block any signal.

Hard checks:

- Maximum total exposure.
- Maximum single-symbol exposure.
- Maximum single-day loss.
- Maximum single-symbol loss.
- Maximum portfolio drawdown.
- Funding cost cap.
- Minimum liquidity.
- API data freshness.
- Position reconciliation success.
- No repeated stop-outs.

Suggested rules:

```text
if account_daily_loss > 3%:
    block new trades

if portfolio_drawdown > 20%:
    reduce all new target weights

if symbol_stopouts >= 2:
    pause symbol until new daily setup

if data_is_stale:
    block all new orders

if position_reconciliation_fails:
    block all new orders
```

## 10. Execution Rules

Execution should be conservative.

Minimum requirements:

- Use limit orders or bounded-slippage market orders.
- Check expected slippage before order.
- Confirm order fill.
- Reconcile actual position after fill.
- Cancel stale orders.
- Record every decision and fill.

Order lifecycle:

```text
signal generated
risk manager approves
order submitted
order acknowledged
fill received
position reconciled
trade log updated
```

If any step fails:

```text
do not submit additional orders
raise alert
reconcile account state
```

## 11. Signal Output Format

Each signal should be written as structured data.

Example:

```json
{
  "timestamp": "2026-05-01T13:15:00Z",
  "symbol": "MU_USDT",
  "mode": "trend",
  "strategy": "trend_reclaim",
  "action": "BUY",
  "target_weight": 0.75,
  "current_weight": 0.0,
  "trend_score": 70,
  "volatility_score": 0,
  "entry_price_reference": 513.97,
  "stop_price": 421.45,
  "exit_rule": "two_daily_closes_below_ema20",
  "reason": "clean leader, trend structure valid"
}
```

Possible actions:

- `BUY`
- `SELL`
- `HOLD`
- `REDUCE`
- `CASH`
- `BLOCKED`

## 12. Paper Trading Before Auto Execution

Do not connect auto-trading first.

Recommended rollout:

1. Build signal-only engine.
2. Run daily + 15m polling without orders.
3. Save all signals.
4. Compare signal decisions with expected playbook behavior.
5. Run paper execution.
6. Validate portfolio and position reconciliation.
7. Only then enable small-size live orders.

## 13. Minimum Viable Live System

MVP components:

```text
data/
  gate_client.py
  daily_bar_loader.py
  funding_loader.py

strategy/
  regime.py
  trend_reclaim.py
  intraday_campaign.py
  portfolio_selector.py
  risk_manager.py

execution/
  signal_logger.py
  paper_broker.py
  gate_broker.py

runtime/
  daily_job.py
  intraday_15m_job.py
  account_monitor.py
```

Start with:

```text
signal_logger + paper_broker
```

Then add:

```text
gate_broker
```

only after signal behavior is stable.

## 14. Current Practical Recommendation

Given current research:

- Use Trend Reclaim as the main strategy in clean early trends.
- Use 15m Campaign only as a defensive high-volatility strategy.
- Use portfolio selection to avoid buying every signal.
- Let cash be the default when the regime is poor.
- Prioritize holding a clean core winner over chasing short-term rank changes.

