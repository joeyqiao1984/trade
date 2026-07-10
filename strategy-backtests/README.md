# Strategy Backtests

This folder contains the strategy research and backtest artifacts discussed in the session.

## Main strategies

### 1. 15m campaign pyramiding strategy

Earlier intraday/campaign strategy:

- 15m entry.
- 2.5x 15m ATR initial stop.
- 0.75x max notional for the aggressive target version.
- Campaign-level profit floor.
- Add-on positions allowed.
- Fees, slippage, and funding included.

Main files:

- `mu_3m_backtest.py`
- `intc_rule_backtest.py`
- `nbis_rule_backtest.py`
- `june_campaign_three_compare.py`

### 2. Trend reclaim strategy

Later trend-holding strategy:

- One trend entry after reclaim.
- 90% target notional in single-symbol tests.
- No pyramiding.
- 18% hard stop.
- Exit after two regular-session daily closes below EMA20.
- Fees, slippage, and funding included.

Main files:

- `nbis_trend_reclaim_strategy.py`
- `mu_trend_reclaim_strategy.py`
- `intc_trend_reclaim_strategy.py`
- `june_trend_reclaim_compare.py`

### 3. Portfolio selection

Candidate-pool and capital-allocation tests over:

- MU
- NBIS
- INTC
- AMD
- SNDK
- MRVL
- DELL

Main files:

- `portfolio_selection_optimized.py`
- `portfolio_selection_optimized_report.md`
- `portfolio_selection_optimized_trades.csv`
- `portfolio_selection_optimized_equity.csv`
- `portfolio_selection_may_expanded_report.md`

## Key results

### Trend reclaim single-symbol tests

| Symbol | Strategy return | Max drawdown |
|---|---:|---:|
| MU | 103.67% | -20.21% |
| NBIS | 40.27% | -24.90% |
| INTC | 60.73% | -17.25% |

### June-only comparison

June 2026 onward showed high-volatility / late-stage behavior.

The trend reclaim strategy performed poorly when started in June, while the 15m campaign strategy was more defensive.

### Optimized portfolio selection

Initial capital: 10,000 USDT  
Period: 2026-05-01 to 2026-07-09  
Candidate pool: MU, NBIS, INTC, AMD, SNDK, MRVL, DELL

| Plan | Final equity | Return | Max drawdown |
|---|---:|---:|---:|
| MU only, 50% allocation | 14,141.05 | 41.41% | -14.56% |
| Mechanical 7-symbol rotation | 12,407.65 | 24.08% | -15.22% |
| Optimized 7-symbol portfolio | 16,858.92 | 68.59% | -20.82% |

## Notes

- This is research/backtesting material, not financial advice.
- All tests use historical data and are subject to overfitting risk.
- Gate stock futures data, Nasdaq historical daily data, fees, slippage, and funding were included where available.
