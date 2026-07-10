# Trading Strategy Playbook

This document records the strategy decisions that came out of the research session.

It is intended to preserve the operating logic behind the backtest files, not just the raw results.

## 1. Strategy Summary

There are two active strategy families:

| Strategy | Best environment | Role |
|---|---|---|
| Trend Reclaim Strategy | Early / middle trend, clean main uptrend | Main profit strategy |
| 15m Campaign Pyramiding Strategy | High-volatility / late-stage trend, noisy breakouts | Defensive / tactical strategy |

The core lesson from the tests:

- Strong early trends should be held, not over-traded.
- Late-stage high volatility should not be attacked with heavy trend positions.
- If no clean setup exists, cash is a valid position.

## 2. Trend Reclaim Strategy

The trend reclaim strategy is designed to capture a large swing with minimal trading.

Core rules:

- One primary entry after reclaim.
- No frequent add-ons.
- No intraday partial profit-taking.
- Default single-symbol target notional: 90%.
- Hard stop: 18% below entry execution price.
- Exit after two regular-session daily closes below EMA20, next regular-session open.
- Exit immediately if EMA50 is clearly broken in portfolio-level logic.
- Fees, slippage, and funding are included.

Observed single-symbol results:

| Symbol | Strategy return | Max drawdown | Notes |
|---|---:|---:|---|
| MU | 103.67% | -20.21% | Strong early trend capture |
| NBIS | 40.27% | -24.90% | Achieved 40% target |
| INTC | 60.73% | -17.25% | Better return/drawdown than 15m campaign |

Use this strategy when:

- Price is above EMA20 and EMA50.
- EMA20 is rising.
- Price is not too far above EMA20.
- ATR / price is not extreme.
- The setup is early or middle trend, not late-stage blow-off.

Avoid new trend-reclaim entries when:

- Price is far above EMA20.
- 10-day or 20-day gain is already extreme.
- ATR / price is too high.
- The name is in late-stage high-volatility chop.
- Funding cost is too large relative to expected upside.

## 3. 15m Campaign Pyramiding Strategy

The 15m campaign strategy is more tactical.

Core rules in the current aggressive version:

- 15m entry.
- 2.5x 15m ATR initial stop.
- Max notional: 0.75x.
- Campaign-level profit floor.
- Add-on positions allowed.
- Add-on risk is managed at campaign level.
- Fees, slippage, and funding are included.

This strategy is not the best tool for clean main trends. It tends to:

- Take partial profits too early.
- Add in noisy locations.
- Get shaken out by campaign floor stops.

But it is more defensive in late-stage high-volatility periods.

June-only comparison:

| Symbol | Trend Reclaim Strategy | 15m Campaign Strategy | Better June behavior |
|---|---:|---:|---|
| MU | -16.42% | -3.96% | 15m campaign |
| NBIS | -13.06% | -6.11% | 15m campaign |
| INTC | -4.09% | -3.96% | Similar, 15m slightly better |

Use this strategy when:

- The daily trend is not fully broken.
- The name is already extended.
- Volatility is elevated.
- Clean trend entries are too risky.
- The goal is defensive participation, not maximum trend capture.

## 4. Regime Detection

The system should classify each symbol daily after the US regular-session close.

Suggested factors:

| Factor | Trend positive | Risk / volatility warning |
|---|---|---|
| EMA structure | Close > EMA20 > EMA50 | Close below EMA20 or EMA50 |
| EMA20 slope | Rising | Flat or falling |
| 20-day high proximity | Near or breaking highs | Failed highs |
| Distance from EMA20 | Within 10%-12% | Above 15% or below EMA20 |
| ATR / price | Below 7%-8% | Above 8%-10% |
| 10-day gain | Controlled | Above 30% |
| 20-day gain | Controlled | Above 60% plus high distance from EMA20 |

Example regime logic:

```text
if trend_score >= 70 and volatility_score < 40:
    mode = trend
elif volatility_score >= 40 and daily trend is not broken:
    mode = intraday / defensive
elif close < EMA50 or trend_score < 35:
    mode = cash
else:
    mode = watch
```

Important rule:

```text
Overheated means "do not buy more".
It does not automatically mean "sell an existing winner".
```

Existing winners should be sold only when the trend is damaged.

## 5. Strategy Switching Rules

The strategy should not switch intraday.

Recommended process:

1. Daily close updates market regime.
2. Next trading day uses the selected mode.
3. 15m data is used for execution, not for changing the higher-level mode.
4. Existing positions are managed by exit rules.
5. New entries are blocked when the regime is not clean.

Switch from Trend Reclaim to defensive / no-new-buy when:

- Price is far above EMA20.
- 10-day gain is extreme.
- ATR / price expands sharply.
- Long upper wicks or failed breakouts appear.
- Funding becomes too expensive.

Exit the trend position when:

- Two daily closes below EMA20.
- Close below EMA50.
- Large profit drawdown after substantial unrealized gain.

Switch from defensive / watch back to Trend Reclaim only when:

- Price reclaims EMA20.
- EMA20 is rising again.
- ATR / price compresses.
- The setup is no longer far above EMA20.
- The signal persists for more than one day.

## 6. Portfolio Selection

The portfolio layer decides what to buy when capital is limited.

Do not buy every signal.

Recommended flow:

```text
1. Filter invalid symbols.
2. Score remaining symbols.
3. Rank by trend quality minus volatility penalty.
4. Keep existing core winners unless trend is damaged.
5. Buy only clean new candidates.
6. Hold cash if nothing is attractive.
```

Hard filters:

- Mode is cash.
- Close below EMA50.
- ATR / price too high.
- Funding too expensive.
- Recent repeated stop-outs.
- Liquidity too low.

Scoring concept:

```text
rank = trend_score - 0.5 * volatility_score
```

New entries are stricter than hold decisions:

- trend_score >= 70
- volatility_score < 40
- ATR / price <= 8%
- distance from EMA20 <= 12%
- 10-day gain <= 30%
- preferably signal persists for two days

Existing holdings are not sold just because another symbol scores slightly better.

Switch only if:

```text
new_score - old_score >= 15 to 20 points
```

or the old holding triggers an exit condition.

## 7. Position Sizing

Position size depends on regime.

| Regime | Suggested exposure |
|---|---:|
| Clean early trend | 70%-90% |
| Middle trend | 50%-70% |
| High-volatility / late-stage | 20%-40% |
| Watch / unclear | 0%-20% |
| Broken trend | 0% |

Portfolio-level optimized test used:

- Candidate pool: MU, NBIS, INTC, AMD, SNDK, MRVL, DELL.
- First clean leader can receive 75%.
- A second clean trend can receive 20%.
- Existing core positions are locked until real exit conditions appear.

Optimized portfolio result:

| Plan | Final equity | Return | Max drawdown |
|---|---:|---:|---:|
| MU only, 50% allocation | 14,141.05 | 41.41% | -14.56% |
| Mechanical 7-symbol rotation | 12,407.65 | 24.08% | -15.22% |
| Optimized 7-symbol portfolio | 16,858.92 | 68.59% | -20.82% |

Main optimized decisions:

- 2026-05-01: Buy MU, 75% core allocation.
- 2026-05-05: Buy MRVL, 20% auxiliary allocation.
- 2026-07-06: Sell MU after two daily closes below EMA20.
- 2026-07-07: Sell MRVL after two daily closes below EMA20.

## 8. Live Trading Loop

The live system should not require manual chart watching.

Suggested polling:

| Data | Frequency | Purpose |
|---|---:|---|
| Daily bars | After US close | Regime detection and strategy selection |
| 15m bars | Every 15 minutes | Entry / execution / tactical management |
| Funding | Every 8 hours | Carry cost and risk control |
| Account / positions | Every 1-5 minutes | Risk and order-state checks |

Live engine structure:

```text
data_fetcher
    Gate 15m bars
    Daily bars
    Funding
    Account / positions

market_regime
    trend / intraday / cash / watch

strategy_engine
    trend_reclaim_strategy
    intraday_campaign_strategy

risk_manager
    exposure limits
    max loss limits
    funding filters
    repeated loss pause

execution_engine
    orders
    exits
    fills

reporting
    daily status
    signal log
    trade log
    exception alerts
```

Daily output should include:

```text
symbol
mode
trend_score
volatility_score
recommended_position
current_position
action: BUY / SELL / HOLD / CASH
reason
```

## 9. Risk Rules

Recommended hard controls:

- Single-symbol max exposure.
- Portfolio max exposure.
- Single-day max loss.
- Single-symbol max loss.
- Funding cost cap.
- No new entries after repeated stop-outs.
- No new entries during data/API errors.
- No trading if slippage is abnormal.

## 10. Known Risks

- The sample set is small.
- Results may be overfit to a strong 2026 semiconductor / AI-stock trend period.
- Funding assumptions depend on historical Gate futures data.
- Nasdaq and Gate price series can diverge.
- Some Gate stock contracts launch after the stock history starts.
- Public data quality and availability can change.
- A live trading system needs robust order handling, API error handling, and reconciliation.

## 11. Next Steps

Recommended next work:

1. Build a signal-only live engine first.
2. Run paper trading for several days.
3. Record daily regime, signal, and portfolio decisions.
4. Add automated data validation.
5. Add position reconciliation against Gate account.
6. Only after stable signal output, connect order execution.
