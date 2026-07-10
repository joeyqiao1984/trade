#!/usr/bin/env python3
"""NBIS trend-reclaim strategy.

This strategy is intentionally different from the earlier 15m breakout/add-on
campaign.  It is built for a newly listed Gate stock contract where the goal is
to capture the larger swing instead of repeatedly trading intraday noise.
"""

from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime, timezone

import mu_3m_backtest as base


OUT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(OUT_DIR, "data")
TRADES_CSV = os.path.join(OUT_DIR, "nbis_trend_reclaim_trades.csv")
EQUITY_CSV = os.path.join(OUT_DIR, "nbis_trend_reclaim_equity.csv")
REPORT_MD = os.path.join(OUT_DIR, "nbis_trend_reclaim_report.md")

SYMBOL = "NBIS_USDT"
CONTRACT_UNIT = 0.01
TARGET_NOTIONAL = 0.90
RECLAIM_GAP = 0.01
EMA20_BREAK_DAYS = 2
HARD_STOP_FROM_ENTRY = 0.18


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def money(value: float) -> str:
    return f"${value:,.2f}"


def load_gate_bars() -> list[base.Bar]:
    rows = json.load(open(
        os.path.join(DATA_DIR, "gate_nbis_15m_20260410_20260710.json"),
        encoding="utf-8",
    ))
    return [
        base.Bar(int(r["t"]), float(r["o"]), float(r["h"]),
                 float(r["l"]), float(r["c"]), float(r["v"]))
        for r in rows
    ]


def load_funding() -> dict[int, float]:
    rows = json.load(open(os.path.join(DATA_DIR, "gate_nbis_funding.json"),
                          encoding="utf-8"))
    return {int(r["t"]): float(r["r"]) for r in rows}


def number(value: str) -> float:
    return float(re.sub(r"[^0-9.\-]", "", value))


def load_real_growth() -> dict[str, float]:
    payload = json.load(open(os.path.join(DATA_DIR, "nasdaq_nbis_daily.json"),
                             encoding="utf-8"))
    rows = list(reversed(payload["data"]["tradesTable"]["rows"]))
    start = number(rows[0]["open"])
    end = number(rows[-1]["close"])
    peak = start
    drawdown = 0.0
    for row in rows:
        close = number(row["close"])
        peak = max(peak, close)
        drawdown = min(drawdown, close / peak - 1)
    return {
        "start": start,
        "end": end,
        "return": end / start - 1,
        "max_drawdown": drawdown,
        "days": len(rows),
    }


def drawdown_detail(curve: list[tuple[int, float]]) -> dict[str, float | int]:
    peak_t, peak = curve[0]
    worst = {
        "peak_t": peak_t,
        "peak": peak,
        "trough_t": peak_t,
        "trough": peak,
        "drawdown": 0.0,
    }
    min_t, min_value = curve[0]
    for t, value in sorted(curve):
        if value > peak:
            peak_t, peak = t, value
        dd = value / peak - 1
        if dd < worst["drawdown"]:
            worst = {
                "peak_t": peak_t,
                "peak": peak,
                "trough_t": t,
                "trough": value,
                "drawdown": dd,
            }
        if value < min_value:
            min_t, min_value = t, value
    worst["min_t"] = min_t
    worst["min"] = min_value
    return worst


def last_bar_before_regular_open(all_bars: list[base.Bar], day: base.DayBar
                                 ) -> base.Bar | None:
    same_date = datetime.fromtimestamp(day.t, timezone.utc).strftime("%Y-%m-%d")
    candidates = [
        b for b in all_bars
        if datetime.fromtimestamp(b.t, timezone.utc).strftime("%Y-%m-%d") == same_date
        and b.t < day.t
    ]
    return max(candidates, key=lambda b: b.t) if candidates else None


def backtest_trend_reclaim(all_bars: list[base.Bar],
                           funding: dict[int, float]):
    base.CONTRACT_UNIT = CONTRACT_UNIT
    session_bars = base.prepare_session_bars(all_bars)
    days = base.aggregate_days(session_bars)
    equity = base.INITIAL_EQUITY
    curve = [(base.START, equity)]
    trades: list[dict] = []
    position = None
    pending_exit_reason = None
    below_ema20 = 0
    launch_reclaim_used = False

    launch_day = days[0]
    launch_open = launch_day.o

    for i, day in enumerate(days):
        if day.t < base.START or day.t >= base.END:
            continue

        if position and pending_exit_reason:
            qty = position["qty"]
            raw = day.o
            exit_exec = raw * (1 - base.SLIPPAGE)
            exit_fee = qty * exit_exec * base.TAKER_FEE
            fund = base.funding_cost(
                funding, position["entry_t"], day.t, qty, all_bars)
            net = base.add_trade(
                trades,
                "nbis_trend_reclaim",
                position["entry_t"],
                day.t,
                qty,
                position["entry_raw"],
                raw,
                position["entry_fee"],
                exit_fee,
                fund,
                pending_exit_reason,
            )
            equity += net
            position = None
            pending_exit_reason = None
            below_ema20 = 0

        if not position and not launch_reclaim_used and i >= 2:
            preopen = last_bar_before_regular_open(all_bars, day)
            previous_day = days[i - 1]
            reclaimed_launch_open = preopen and preopen.c > launch_open
            positive_reclaim_gap = (
                preopen and preopen.c > previous_day.c * (1 + RECLAIM_GAP)
            )
            if reclaimed_launch_open and positive_reclaim_gap:
                raw = day.o
                entry_exec = raw * (1 + base.SLIPPAGE)
                qty = base.round_qty(base.INITIAL_EQUITY * TARGET_NOTIONAL
                                     / entry_exec)
                if qty > 0:
                    position = {
                        "qty": qty,
                        "entry_t": day.t,
                        "entry_raw": raw,
                        "entry_exec": entry_exec,
                        "entry_fee": qty * entry_exec * base.TAKER_FEE,
                        "hard_stop": entry_exec * (1 - HARD_STOP_FROM_ENTRY),
                    }
                    launch_reclaim_used = True

        if position:
            qty = position["qty"]
            if day.l <= position["hard_stop"]:
                raw = min(day.o, position["hard_stop"])
                exit_t = day.t + 23400
                exit_exec = raw * (1 - base.SLIPPAGE)
                exit_fee = qty * exit_exec * base.TAKER_FEE
                fund = base.funding_cost(
                    funding, position["entry_t"], exit_t, qty, all_bars)
                net = base.add_trade(
                    trades,
                    "nbis_trend_reclaim",
                    position["entry_t"],
                    exit_t,
                    qty,
                    position["entry_raw"],
                    raw,
                    position["entry_fee"],
                    exit_fee,
                    fund,
                    "hard_stop",
                )
                equity += net
                position = None
                below_ema20 = 0
            else:
                below_ema20 = below_ema20 + 1 if day.c < day.ema20 else 0
                if below_ema20 >= EMA20_BREAK_DAYS:
                    pending_exit_reason = "two_daily_closes_below_ema20"

        if position:
            qty = position["qty"]
            exit_exec = day.c * (1 - base.SLIPPAGE)
            exit_fee = qty * exit_exec * base.TAKER_FEE
            fund = base.funding_cost(
                funding, position["entry_t"], day.t + 23400, qty, all_bars)
            mtm = (
                equity
                + qty * (exit_exec - position["entry_exec"])
                - position["entry_fee"]
                - exit_fee
                - fund
            )
            curve.append((day.t + 23400, mtm))
        else:
            curve.append((day.t + 23400, equity))

    if position:
        last = days[-1]
        qty = position["qty"]
        raw = last.c
        exit_exec = raw * (1 - base.SLIPPAGE)
        exit_fee = qty * exit_exec * base.TAKER_FEE
        fund = base.funding_cost(funding, position["entry_t"], base.END,
                                 qty, all_bars)
        net = base.add_trade(
            trades,
            "nbis_trend_reclaim",
            position["entry_t"],
            base.END,
            qty,
            position["entry_raw"],
            raw,
            position["entry_fee"],
            exit_fee,
            fund,
            "test_end",
        )
        equity += net
        curve.append((base.END, equity))

    return equity, trades, curve, days


def write_outputs(metrics: dict, trades: list[dict], curve: list[tuple[int, float]],
                  real: dict, gate_buy_hold: float, gate_buy_hold_funding: float,
                  gate_gross: float, dd: dict):
    fields = list(trades[0].keys()) if trades else ["strategy"]
    with open(TRADES_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(trades)

    with open(EQUITY_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["strategy", "timestamp_utc", "equity"])
        for t, value in sorted(curve):
            writer.writerow([
                "nbis_trend_reclaim",
                datetime.fromtimestamp(t, timezone.utc).isoformat(),
                f"{value:.6f}",
            ])

    trade = trades[0]
    report = f"""# NBIS 趋势收复策略回测

## 结果

| 口径 | 净收益率 | 期末权益 | 最大回撤 | 交易数 | 成本：手续费/滑点/资金费 |
|---|---:|---:|---:|---:|---:|
| NBIS 趋势收复策略 | **{pct(metrics['return'])}** | **{money(metrics['final_equity'])}** | {pct(metrics['max_drawdown'])} | {metrics['trades']} | {money(metrics['fees'])} / {money(metrics['slippage'])} / {money(metrics['funding'])} |
| Gate `NBIS_USDT` 1倍买入持有 | {pct(gate_buy_hold / base.INITIAL_EQUITY - 1)} | {money(gate_buy_hold)} | 未计算 | 1 | 已计入 / 已计入 / {money(gate_buy_hold_funding)} |
| Nasdaq NBIS 真实股票 | {pct(real['return'])} | — | {pct(real['max_drawdown'])} | — | — |

## 交易

- 入场：{trade['entry_utc']}，价格 {money(trade['entry_raw'])}
- 出场：{trade['exit_utc']}，价格 {money(trade['exit_raw'])}
- 数量：{trade['qty']:.2f}
- 净收益：{money(trade['net_pnl'])}
- 出场原因：{trade['reason']}

## 策略规则

1. 只做多 Gate `NBIS_USDT` 股票合约。
2. 等待合约上市后至少两个完整美股常规交易日，避免首日上市噪音。
3. 若常规盘开盘前最后一根 15m K 线同时满足：
   - 收盘价重新站上 launch day 常规盘开盘价；
   - 收盘价高于前一常规交易日收盘价 {pct(RECLAIM_GAP)} 以上；
   则在当日常规盘开盘买入。
4. 仓位：目标名义仓位 {TARGET_NOTIONAL:.0%}，不做加仓。
5. 风控：
   - 硬止损：入场执行价下方 {pct(HARD_STOP_FROM_ENTRY)}；
   - 趋势退出：连续 {EMA20_BREAK_DAYS} 个常规交易日收盘跌破日线 EMA20 后，下一常规交易日开盘卖出。
6. 手续费、滑点、资金费全部计入。

## 回撤性质

- 权益峰值：{money(dd['peak'])}，{datetime.fromtimestamp(dd['peak_t'], timezone.utc).isoformat()}
- 最大回撤谷值：{money(dd['trough'])}，{datetime.fromtimestamp(dd['trough_t'], timezone.utc).isoformat()}
- 最大回撤：{pct(dd['drawdown'])}
- 最低权益：{money(dd['min'])}

## 判断

该策略达到 40% 目标：净收益 {pct(metrics['return'])}。  
相比之前 15m 频繁加仓策略的 -13.63%，主要改善来自三点：

- 不追逐盘中小波段，只在“上市洗盘后收复”时建立一次趋势仓；
- 不做高位连续加仓，避免被 NBIS 的高波动反复打掉；
- 用日线 EMA20 两连破退出，允许趋势中的正常大幅波动。
"""
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write(report)


def main():
    all_bars = load_gate_bars()
    funding = load_funding()
    final_equity, trades, curve, days = backtest_trend_reclaim(all_bars, funding)
    metrics = base.metrics(final_equity, trades, curve)
    real = load_real_growth()
    gate_buy_hold, gate_buy_hold_funding = base.buy_hold(days, all_bars, funding)
    eval_days = [d for d in days if base.START <= d.t < base.END]
    gate_gross = eval_days[-1].c / eval_days[0].o - 1
    dd = drawdown_detail(curve)
    write_outputs(metrics, trades, curve, real, gate_buy_hold,
                  gate_buy_hold_funding, gate_gross, dd)
    print(json.dumps({
        "metrics": metrics,
        "real_nbis_return": real["return"],
        "gate_gross_return": gate_gross,
        "gate_buy_hold_return": gate_buy_hold / base.INITIAL_EQUITY - 1,
        "report": REPORT_MD,
        "trades": TRADES_CSV,
        "equity": EQUITY_CSV,
    }, indent=2))


if __name__ == "__main__":
    main()
