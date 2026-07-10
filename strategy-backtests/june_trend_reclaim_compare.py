#!/usr/bin/env python3
"""Compare trend-reclaim strategy on MU/NBIS/INTC from June 2026."""

from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime, timezone

import mu_3m_backtest as base


JUNE_START = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp())
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(OUT_DIR, "data")
REPORT_MD = os.path.join(OUT_DIR, "june_trend_reclaim_compare.md")
TRADES_CSV = os.path.join(OUT_DIR, "june_trend_reclaim_trades.csv")
EQUITY_CSV = os.path.join(OUT_DIR, "june_trend_reclaim_equity.csv")

TARGET_NOTIONAL = 0.90
RECLAIM_GAP = 0.01
EMA20_BREAK_DAYS = 2
HARD_STOP_FROM_ENTRY = 0.18


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def money(value: float) -> str:
    return f"${value:,.2f}"


def load_bars(path: str) -> list[base.Bar]:
    rows = json.load(open(path, encoding="utf-8"))
    return [
        base.Bar(int(r["t"]), float(r["o"]), float(r["h"]),
                 float(r["l"]), float(r["c"]), float(r["v"]))
        for r in rows
    ]


def load_funding(path: str) -> dict[int, float]:
    rows = json.load(open(path, encoding="utf-8"))
    return {int(r["t"]): float(r["r"]) for r in rows}


def number(value: str) -> float:
    return float(re.sub(r"[^0-9.\-]", "", value))


def real_growth(path: str) -> dict:
    payload = json.load(open(path, encoding="utf-8"))
    rows = list(reversed(payload["data"]["tradesTable"]["rows"]))
    selected = [
        row for row in rows
        if datetime.strptime(row["date"], "%m/%d/%Y") >= datetime(2026, 6, 1)
    ]
    start = number(selected[0]["open"])
    end = number(selected[-1]["close"])
    peak = start
    drawdown = 0.0
    for row in selected:
        close = number(row["close"])
        peak = max(peak, close)
        drawdown = min(drawdown, close / peak - 1)
    return {
        "first": selected[0]["date"],
        "last": selected[-1]["date"],
        "start": start,
        "end": end,
        "return": end / start - 1,
        "max_drawdown": drawdown,
        "days": len(selected),
    }


def last_bar_before_regular_open(all_bars: list[base.Bar], day: base.DayBar
                                 ) -> base.Bar | None:
    same_date = datetime.fromtimestamp(day.t, timezone.utc).strftime("%Y-%m-%d")
    candidates = [
        b for b in all_bars
        if datetime.fromtimestamp(b.t, timezone.utc).strftime("%Y-%m-%d") == same_date
        and b.t < day.t
    ]
    return max(candidates, key=lambda b: b.t) if candidates else None


def run_trend_reclaim(symbol: str, bars: list[base.Bar], funding: dict[int, float],
                      contract_unit: float) -> tuple[float, list[dict],
                                                     list[tuple[int, float]],
                                                     list[base.DayBar]]:
    base.CONTRACT_UNIT = contract_unit
    session_bars = base.prepare_session_bars(bars)
    days = base.aggregate_days(session_bars)
    eval_days = [d for d in days if JUNE_START <= d.t < base.END]
    if len(eval_days) < 3:
        return base.INITIAL_EQUITY, [], [(JUNE_START, base.INITIAL_EQUITY)], days

    equity = base.INITIAL_EQUITY
    curve = [(JUNE_START, equity)]
    trades: list[dict] = []
    position = None
    pending_exit_reason = None
    below_ema20 = 0
    reclaim_used = False

    anchor_open = eval_days[0].o

    for i, day in enumerate(days):
        if day.t < JUNE_START or day.t >= base.END:
            continue

        if position and pending_exit_reason:
            qty = position["qty"]
            raw = day.o
            exit_exec = raw * (1 - base.SLIPPAGE)
            exit_fee = qty * exit_exec * base.TAKER_FEE
            fund = base.funding_cost(funding, position["entry_t"], day.t, qty, bars)
            net = base.add_trade(
                trades,
                f"{symbol.lower()}_june_trend_reclaim",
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

        eval_index = eval_days.index(day) if day in eval_days else -1
        if not position and not reclaim_used and eval_index >= 2:
            preopen = last_bar_before_regular_open(bars, day)
            previous_day = days[days.index(day) - 1]
            reclaimed_anchor = preopen and preopen.c > anchor_open
            positive_reclaim_gap = (
                preopen and preopen.c > previous_day.c * (1 + RECLAIM_GAP)
            )
            if reclaimed_anchor and positive_reclaim_gap:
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
                    reclaim_used = True

        if position:
            qty = position["qty"]
            if day.l <= position["hard_stop"]:
                raw = min(day.o, position["hard_stop"])
                exit_t = day.t + 23400
                exit_exec = raw * (1 - base.SLIPPAGE)
                exit_fee = qty * exit_exec * base.TAKER_FEE
                fund = base.funding_cost(funding, position["entry_t"], exit_t,
                                         qty, bars)
                net = base.add_trade(
                    trades,
                    f"{symbol.lower()}_june_trend_reclaim",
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
            fund = base.funding_cost(funding, position["entry_t"], day.t + 23400,
                                     qty, bars)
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
        last = eval_days[-1]
        qty = position["qty"]
        raw = last.c
        exit_exec = raw * (1 - base.SLIPPAGE)
        exit_fee = qty * exit_exec * base.TAKER_FEE
        fund = base.funding_cost(funding, position["entry_t"], base.END, qty, bars)
        net = base.add_trade(
            trades,
            f"{symbol.lower()}_june_trend_reclaim",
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


def run_symbol(symbol: str, bars_file: str, funding_file: str, real_file: str,
               contract_unit: float) -> dict:
    bars = load_bars(os.path.join(DATA_DIR, bars_file))
    funding = load_funding(os.path.join(DATA_DIR, funding_file))
    final_equity, trades, curve, days = run_trend_reclaim(
        symbol, bars, funding, contract_unit)
    metrics = base.metrics(final_equity, trades, curve)
    eval_days = [d for d in days if JUNE_START <= d.t < base.END]
    gate_gross = eval_days[-1].c / eval_days[0].o - 1

    original_start = base.START
    try:
        base.START = JUNE_START
        base.CONTRACT_UNIT = contract_unit
        benchmark, benchmark_funding = base.buy_hold(days, bars, funding)
    finally:
        base.START = original_start

    return {
        "symbol": symbol,
        "metrics": metrics,
        "trades": trades,
        "curve": curve,
        "real": real_growth(os.path.join(DATA_DIR, real_file)),
        "gate_gross": gate_gross,
        "benchmark": benchmark,
        "benchmark_return": benchmark / base.INITIAL_EQUITY - 1,
        "benchmark_funding": benchmark_funding,
    }


def main():
    original_start = base.START
    try:
        base.START = JUNE_START
        results = [
            run_symbol("MU", "gate_mu_15m_20260410_20260710.json",
                       "gate_mu_funding.json", "nasdaq_mu_daily.json", 0.01),
            run_symbol("NBIS", "gate_nbis_15m_20260410_20260710.json",
                       "gate_nbis_funding.json", "nasdaq_nbis_daily.json", 0.01),
            run_symbol("INTC", "gate_intc_15m_20260410_20260710.json",
                       "gate_intc_funding.json", "nasdaq_intc_daily.json", 0.1),
        ]
    finally:
        base.START = original_start

    all_trades = [t for r in results for t in r["trades"]]
    fields = list(all_trades[0].keys()) if all_trades else ["strategy"]
    with open(TRADES_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(all_trades)

    with open(EQUITY_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["symbol", "strategy", "timestamp_utc", "equity"])
        for r in results:
            for t, value in sorted(r["curve"]):
                writer.writerow([
                    r["symbol"],
                    "june_trend_reclaim",
                    datetime.fromtimestamp(t, timezone.utc).isoformat(),
                    f"{value:.6f}",
                ])

    rows = "\n".join(
        f"| {r['symbol']} | {pct(r['metrics']['return'])} | "
        f"{pct(r['metrics']['max_drawdown'])} | {r['metrics']['trades']} | "
        f"{pct(r['real']['return'])} | {pct(r['real']['max_drawdown'])} | "
        f"{pct(r['gate_gross'])} | {pct(r['benchmark_return'])} | "
        f"{money(r['metrics']['fees'])} / {money(r['metrics']['slippage'])} / {money(r['metrics']['funding'])} |"
        for r in results
    )
    detail = "\n".join(
        f"- {r['symbol']}：真实股票 {money(r['real']['start'])} → "
        f"{money(r['real']['end'])}，真实涨幅 {pct(r['real']['return'])}；"
        f"策略收益 {pct(r['metrics']['return'])}，Gate 1倍扣成本 "
        f"{pct(r['benchmark_return'])}。"
        for r in results
    )
    report = f"""# MU / NBIS / INTC 2026年6月至今趋势收复策略对比

测试区间：2026-06-01 00:00 UTC 至 2026-07-10 00:00 UTC。  
真实股票数据最后交易日：{results[0]['real']['last']}。

## 结果

| 标的 | 策略收益 | 策略最大回撤 | 交易数 | 真实股票涨幅 | 真实股票最大回撤 | Gate价格涨幅 | Gate 1倍持有扣成本 | 策略成本：手续费/滑点/资金费 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
{rows}

## 明细

{detail}

## 规则

- 使用同一套趋势收复策略，未针对单个标的优化。
- 6月版锚点：2026-06-01 之后第一个常规交易日开盘价。
- 至少等待两个完整常规交易日。
- 常规盘开盘前最后一根 15m K 线收复锚点，且高于前一常规交易日收盘价 1% 以上，则常规盘开盘买入。
- 仓位 90%，不加仓。
- 硬止损：入场价下方 18%。
- 连续两个常规交易日收盘跌破日线 EMA20 后，下一常规交易日开盘卖出。
- 手续费、滑点、资金费全部计入。
"""
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write(report)

    print(json.dumps({
        r["symbol"]: {
            "strategy_return": r["metrics"]["return"],
            "strategy_mdd": r["metrics"]["max_drawdown"],
            "trades": r["metrics"]["trades"],
            "real_return": r["real"]["return"],
            "gate_buyhold_return": r["benchmark_return"],
        }
        for r in results
    } | {"report": REPORT_MD, "trades": TRADES_CSV, "equity": EQUITY_CSV},
        indent=2))


if __name__ == "__main__":
    main()
