#!/usr/bin/env python3
"""Optimized portfolio selection demo from 2026-05-01.

Universe:
MU, NBIS, INTC, AMD, SNDK, MRVL, DELL.

This version implements the improvements discussed after the first expanded
portfolio test:

- lock the main trend position until a real exit condition appears;
- "overheated" blocks new buys but does not force selling existing winners;
- new positions require cleaner setup quality;
- do not mechanically rotate every day by rank.
"""

from __future__ import annotations

import csv
import json
import math
import os
from dataclasses import dataclass
from datetime import datetime, timezone

import mu_3m_backtest as base


OUT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(OUT_DIR, "data")
REPORT_MD = os.path.join(OUT_DIR, "portfolio_selection_optimized_report.md")
TRADES_CSV = os.path.join(OUT_DIR, "portfolio_selection_optimized_trades.csv")
EQUITY_CSV = os.path.join(OUT_DIR, "portfolio_selection_optimized_equity.csv")

START_DATE = "2026-05-01"
END_DATE = "2026-07-09"
INITIAL_EQUITY = 10_000.0

UNIVERSE = {
    "MU": ("gate_mu_15m_20260410_20260710.json", "gate_mu_funding.json", 0.01),
    "NBIS": ("gate_nbis_15m_20260410_20260710.json", "gate_nbis_funding.json", 0.01),
    "INTC": ("gate_intc_15m_20260410_20260710.json", "gate_intc_funding.json", 0.1),
    "AMD": ("gate_amd_15m_20260410_20260710.json", "gate_amd_funding.json", 0.01),
    "SNDK": ("gate_sndk_15m_20260410_20260710.json", "gate_sndk_funding.json", 0.01),
    "MRVL": ("gate_mrvl_15m_20260410_20260710.json", "gate_mrvl_funding.json", 0.1),
    "DELL": ("gate_dell_15m_20260410_20260710.json", "gate_dell_funding.json", 0.01),
}


@dataclass
class SymbolData:
    bars: list[base.Bar]
    days: list[base.DayBar]
    funding: dict[int, float]
    unit: float


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def money(value: float) -> str:
    return f"${value:,.2f}"


def load_symbol(symbol: str) -> SymbolData:
    bars_file, funding_file, unit = UNIVERSE[symbol]
    rows = json.load(open(os.path.join(DATA_DIR, bars_file), encoding="utf-8"))
    bars = [
        base.Bar(int(r["t"]), float(r["o"]), float(r["h"]),
                 float(r["l"]), float(r["c"]), float(r["v"]))
        for r in rows
    ]
    session = base.prepare_session_bars(bars)
    days = base.aggregate_days(session)
    funding_rows = json.load(open(os.path.join(DATA_DIR, funding_file),
                                  encoding="utf-8"))
    funding = {int(r["t"]): float(r["r"]) for r in funding_rows}
    return SymbolData(bars, days, funding, unit)


def round_qty(symbol: str, qty: float) -> float:
    unit = UNIVERSE[symbol][2]
    return math.floor(qty / unit) * unit


def score_symbol(data: dict[str, SymbolData], symbol: str, date: str) -> dict | None:
    days = data[symbol].days
    index = {d.date: i for i, d in enumerate(days)}
    i = index.get(date)
    if i is None or i < 5:
        return None
    day = days[i]
    close = day.c
    atrp = day.atr14 / close if close else 999.0
    dist20 = close / day.ema20 - 1 if day.ema20 else 999.0
    gain10 = close / days[max(0, i - 10)].c - 1
    gain20 = close / days[max(0, i - 20)].c - 1
    high20 = max(d.h for d in days[max(0, i - 20):i]) if i > 0 else day.h

    trend = 0
    vol = 0
    if close > day.ema20 > day.ema50:
        trend += 25
    if day.ema20 > days[i - 5].ema20:
        trend += 20
    if close >= high20 * 0.98:
        trend += 20
    if abs(dist20) <= 0.12:
        trend += 15
    if atrp < 0.07:
        trend += 10

    # Penalties.  These should block new buying, but existing positions use
    # separate exit rules below.
    if gain10 > 0.30:
        trend -= 20
        vol += 20
    if gain20 > 0.60 and dist20 > 0.15:
        trend -= 20
        vol += 20
    if atrp > 0.08:
        trend -= 25
        vol += 30
    if dist20 > 0.15:
        trend -= 20
        vol += 20
    if close < day.ema20:
        trend -= 20
        vol += 20
    if close < day.ema50:
        trend -= 50
        vol += 30

    trend = max(0, min(100, trend))
    vol = max(0, min(100, vol))
    if close < day.ema50 or trend < 35:
        mode = "cash"
    elif trend >= 70 and vol < 40:
        mode = "trend"
    elif trend >= 50 and vol >= 40 and close > day.ema50:
        mode = "intraday"
    else:
        mode = "watch"

    # New entries are stricter than hold decisions.
    entry_ok = (
        mode == "trend"
        and trend >= 70
        and vol < 40
        and atrp <= 0.08
        and dist20 <= 0.12
        and gain10 <= 0.30
    )

    return {
        "symbol": symbol,
        "date": date,
        "close": close,
        "ema20": day.ema20,
        "ema50": day.ema50,
        "atrp": atrp,
        "dist20": dist20,
        "gain10": gain10,
        "gain20": gain20,
        "trend": trend,
        "vol": vol,
        "mode": mode,
        "entry_ok": entry_ok,
        "rank": trend - 0.5 * vol,
    }


def mark_to_market(cash: float, positions: dict[str, dict],
                   data: dict[str, SymbolData], date: str, use_close: bool) -> float:
    equity = cash
    for symbol, pos in positions.items():
        day = next(d for d in data[symbol].days if d.date == date)
        raw = day.c if use_close else day.o
        equity += pos["qty"] * raw * (1 - base.SLIPPAGE) * (1 - base.TAKER_FEE)
    return equity


def max_drawdown(curve: list[tuple[str, float]]) -> tuple[float, tuple | None]:
    peak = INITIAL_EQUITY
    peak_date = "start"
    worst = 0.0
    trough = None
    for date, value in curve:
        if value > peak:
            peak = value
            peak_date = date
        dd = value / peak - 1
        if dd < worst:
            worst = dd
            trough = (date, value, peak_date, peak)
    return worst, trough


def main():
    original_unit = base.CONTRACT_UNIT
    data = {symbol: load_symbol(symbol) for symbol in UNIVERSE}
    day_maps = {
        symbol: {d.date: d for d in symbol_data.days}
        for symbol, symbol_data in data.items()
    }
    dates = sorted(set.intersection(*[set(m) for m in day_maps.values()]))
    dates = [d for d in dates if START_DATE <= d <= END_DATE]

    cash = INITIAL_EQUITY
    positions: dict[str, dict] = {}
    curve: list[tuple[str, float]] = []
    trades: list[dict] = []
    decisions: list[str] = []
    eligible_streak = {symbol: 0 for symbol in UNIVERSE}
    below_ema20_count = {symbol: 0 for symbol in UNIVERSE}

    for k, date in enumerate(dates):
        signal_date = dates[k - 1] if k > 0 else "2026-04-30"
        scores = {
            symbol: score_symbol(data, symbol, signal_date)
            for symbol in UNIVERSE
        }
        scores = {s: info for s, info in scores.items() if info}

        for symbol, info in scores.items():
            eligible_streak[symbol] = (
                eligible_streak[symbol] + 1 if info["entry_ok"] else 0
            )

        # Accrue funding to today's open for existing positions.
        for symbol, pos in list(positions.items()):
            day = day_maps[symbol][date]
            symbol_data = data[symbol]
            fund = base.funding_cost(
                symbol_data.funding, pos["last_funding_t"], day.t,
                pos["qty"], symbol_data.bars)
            cash -= fund
            pos["funding"] += fund
            pos["last_funding_t"] = day.t

        # Exit rules for existing positions: do not sell just because the name is
        # overheated.  Sell only when the trend is genuinely damaged.
        for symbol, pos in list(positions.items()):
            day = day_maps[symbol][date]
            info = scores.get(symbol)
            if info and info["close"] < info["ema20"]:
                below_ema20_count[symbol] += 1
            else:
                below_ema20_count[symbol] = 0

            peak_price = max(pos["peak_close"], day.c)
            pos["peak_close"] = peak_price
            peak_drawdown = day.c / peak_price - 1
            exit_reason = None
            if info and info["close"] < info["ema50"]:
                exit_reason = "below_ema50"
            elif below_ema20_count[symbol] >= 2:
                exit_reason = "two_closes_below_ema20"
            elif peak_drawdown <= -0.30 and pos["unrealized_peak_pct"] > 0.20:
                exit_reason = "profit_drawdown_30pct"

            if exit_reason:
                raw = day.o
                exit_exec = raw * (1 - base.SLIPPAGE)
                exit_fee = pos["qty"] * exit_exec * base.TAKER_FEE
                cash += pos["qty"] * exit_exec - exit_fee
                trades.append({
                    "date": date,
                    "symbol": symbol,
                    "side": "SELL",
                    "qty": pos["qty"],
                    "raw_price": raw,
                    "fee": exit_fee,
                    "funding": pos["funding"],
                    "cash_after": cash,
                    "reason": exit_reason,
                })
                decisions.append(f"{date}: SELL {symbol} {exit_reason}")
                del positions[symbol]
                below_ema20_count[symbol] = 0

        # Update unrealized peak pct after exits.
        for symbol, pos in positions.items():
            day = day_maps[symbol][date]
            current_pct = day.c / pos["entry_raw"] - 1
            pos["unrealized_peak_pct"] = max(pos["unrealized_peak_pct"], current_pct)

        # Entry rules:
        # - only fill empty slots;
        # - entry must be clean for 2 consecutive signal days, except the first
        #   trading day where we allow one clean signal to avoid artificial delay;
        # - if one candidate clearly leads, allow a 75% core position.
        candidates = [
            info for symbol, info in scores.items()
            if symbol not in positions
            and info["entry_ok"]
            and (eligible_streak[symbol] >= 2 or date == START_DATE)
        ]
        candidates.sort(key=lambda x: x["rank"], reverse=True)

        if candidates:
            equity_open = mark_to_market(cash, positions, data, date, use_close=False)
            held_count = len(positions)
            if held_count == 0:
                lead = (candidates[0]["rank"] - candidates[1]["rank"]
                        if len(candidates) > 1 else 99)
                target_slots = [0.75, 0.20] if lead >= 15 else [0.60, 0.25, 0.15]
            elif held_count == 1:
                target_slots = [0.20]
            else:
                target_slots = []

            for info, slot in zip(candidates, target_slots):
                if len(positions) >= 3:
                    break
                symbol = info["symbol"]
                day = day_maps[symbol][date]
                target_value = equity_open * slot
                buy_value = min(cash * 0.995, target_value)
                if buy_value <= 0:
                    continue
                entry_exec = day.o * (1 + base.SLIPPAGE)
                qty = round_qty(symbol, buy_value / (entry_exec * (1 + base.TAKER_FEE)))
                if qty <= 0:
                    continue
                fee = qty * entry_exec * base.TAKER_FEE
                cost = qty * entry_exec + fee
                if cost > cash:
                    continue
                cash -= cost
                positions[symbol] = {
                    "qty": qty,
                    "entry_raw": day.o,
                    "entry_t": day.t,
                    "last_funding_t": day.t,
                    "peak_close": day.c,
                    "unrealized_peak_pct": max(0.0, day.c / day.o - 1),
                    "funding": 0.0,
                }
                trades.append({
                    "date": date,
                    "symbol": symbol,
                    "side": "BUY",
                    "qty": qty,
                    "raw_price": day.o,
                    "fee": fee,
                    "funding": 0.0,
                    "cash_after": cash,
                    "reason": "clean_trend_entry",
                })
                decisions.append(
                    f"{date}: BUY {symbol} slot={slot:.0%} "
                    f"trend={info['trend']} rank={info['rank']:.1f}"
                )

        curve.append((date, mark_to_market(cash, positions, data, date,
                                           use_close=True)))

    # Liquidate at final close for performance reporting.
    final_date = dates[-1]
    for symbol, pos in list(positions.items()):
        day = day_maps[symbol][final_date]
        symbol_data = data[symbol]
        fund = base.funding_cost(symbol_data.funding, pos["last_funding_t"],
                                 day.t + 23400, pos["qty"], symbol_data.bars)
        cash -= fund
        pos["funding"] += fund
        exit_exec = day.c * (1 - base.SLIPPAGE)
        fee = pos["qty"] * exit_exec * base.TAKER_FEE
        cash += pos["qty"] * exit_exec - fee
        trades.append({
            "date": final_date,
            "symbol": symbol,
            "side": "FINAL_SELL",
            "qty": pos["qty"],
            "raw_price": day.c,
            "fee": fee,
            "funding": pos["funding"],
            "cash_after": cash,
            "reason": "test_end",
        })
        del positions[symbol]

    final_equity = cash
    mdd, trough = max_drawdown(curve)

    with open(TRADES_CSV, "w", newline="", encoding="utf-8") as f:
        fields = list(trades[0].keys()) if trades else ["date"]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(trades)

    with open(EQUITY_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["date", "equity"])
        writer.writerows(curve)

    decision_text = "\n".join(f"- {line}" for line in decisions)
    report = f"""# 优化后组合选择回测

区间：{START_DATE} 至 {END_DATE}  
初始资金：{money(INITIAL_EQUITY)}  
候选池：{", ".join(UNIVERSE)}

## 结果

| 指标 | 数值 |
|---|---:|
| 最终权益 | {money(final_equity)} |
| 净收益 | {money(final_equity - INITIAL_EQUITY)} |
| 收益率 | {pct(final_equity / INITIAL_EQUITY - 1)} |
| 最大回撤 | {pct(mdd)} |

## 与上一版对比

| 方案 | 最终权益 | 收益率 | 最大回撤 |
|---|---:|---:|---:|
| 只买 MU，50%仓位 | $14,141.05 | 41.41% | -14.56% |
| 7票机械轮选 | $12,407.65 | 24.08% | -15.22% |
| 7票优化组合 | {money(final_equity)} | {pct(final_equity / INITIAL_EQUITY - 1)} | {pct(mdd)} |

## 主要决策

{decision_text}

## 规则变化

- 已有主线仓位不因“过热”直接卖出。
- 过热只阻止新开仓或加仓。
- 新买入要求更严格：trend >= 70、vol < 40、ATR/价格 <= 8%、距离EMA20 <= 12%、10日涨幅 <= 30%。
- 新信号默认要求连续两天满足；起始日例外。
- 第一名明显领先时允许 75% 核心仓位，否则分散到 60/25/15。
- 退出只看趋势破坏：跌破EMA50、连续两日跌破EMA20、或浮盈后从峰值回撤30%。
"""
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write(report)

    print(json.dumps({
        "final_equity": final_equity,
        "return": final_equity / INITIAL_EQUITY - 1,
        "max_drawdown": mdd,
        "trough": trough,
        "report": REPORT_MD,
        "trades": TRADES_CSV,
        "equity": EQUITY_CSV,
        "decisions": decisions,
    }, indent=2))

    base.CONTRACT_UNIT = original_unit


if __name__ == "__main__":
    main()
