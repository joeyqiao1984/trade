#!/usr/bin/env python3
"""Compare 15m campaign rule versus real MU/NBIS/INTC growth since June 2026."""

from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone

import mu_3m_backtest as base


JUNE_START = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp())
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(OUT_DIR, "data")
REPORT_MD = os.path.join(OUT_DIR, "june_campaign_three_compare.md")
TRADES_CSV = os.path.join(OUT_DIR, "june_campaign_three_trades.csv")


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


def real_growth(path: str) -> dict:
    payload = json.load(open(path, encoding="utf-8"))
    rows = list(reversed(payload["data"]["tradesTable"]["rows"]))

    def number(value: str) -> float:
        return float(value.replace("$", "").replace(",", ""))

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


def run_symbol(symbol: str, bars_path: str, funding_path: str,
               real_path: str, contract_unit: float) -> dict:
    base.START = JUNE_START
    base.CONTRACT_UNIT = contract_unit

    bars = load_bars(bars_path)
    funding = load_funding(funding_path)
    session = base.prepare_session_bars(bars)
    days = base.aggregate_days(session)

    equity, trades, curve, _ = base.backtest_campaign_risk_pyramiding(
        session, bars, days, funding,
        adverse_atr=1.50,
        min_add_notional_pct=0.05,
        floor_style="loose",
        max_notional_multiple=0.75,
        interval_minutes=15,
        label_suffix=f"_{symbol.lower()}_jun_target80",
        initial_stop_atr_mult=2.5,
    )
    metrics = base.metrics(equity, trades, curve)
    eval_days = [d for d in days if base.START <= d.t < base.END]
    gate_gross = eval_days[-1].c / eval_days[0].o - 1
    benchmark, benchmark_funding = base.buy_hold(days, bars, funding)
    real = real_growth(real_path)

    return {
        "symbol": symbol,
        "metrics": metrics,
        "trades": trades,
        "real": real,
        "gate_gross": gate_gross,
        "benchmark": benchmark,
        "benchmark_return": benchmark / base.INITIAL_EQUITY - 1,
        "benchmark_funding": benchmark_funding,
    }


def main():
    original_start = base.START
    try:
        mu = run_symbol(
            "MU",
            os.path.join(DATA_DIR, "gate_mu_15m_20260410_20260710.json"),
            os.path.join(DATA_DIR, "gate_mu_funding.json"),
            os.path.join(DATA_DIR, "nasdaq_mu_daily.json"),
            0.01,
        )
        intc = run_symbol(
            "INTC",
            os.path.join(DATA_DIR, "gate_intc_15m_20260410_20260710.json"),
            os.path.join(DATA_DIR, "gate_intc_funding.json"),
            os.path.join(DATA_DIR, "nasdaq_intc_daily.json"),
            0.1,
        )
        nbis = run_symbol(
            "NBIS",
            os.path.join(DATA_DIR, "gate_nbis_15m_20260410_20260710.json"),
            os.path.join(DATA_DIR, "gate_nbis_funding.json"),
            os.path.join(DATA_DIR, "nasdaq_nbis_daily.json"),
            0.01,
        )
    finally:
        base.START = original_start

    all_trades = mu["trades"] + nbis["trades"] + intc["trades"]
    fields = list(all_trades[0].keys()) if all_trades else ["strategy"]
    with open(TRADES_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(all_trades)

    report = f"""# MU / NBIS / INTC 2026年6月至今 15m组合风险加仓策略对比

## 结论

测试区间：2026-06-01 00:00 UTC 至 2026-07-10 00:00 UTC。真实股票数据最后一个交易日为 {mu['real']['last']}。

| 标的 | 当前策略收益 | 策略最大回撤 | 真实股票增长 | Gate合约价格增长 | Gate 1倍持有扣成本 | 策略 / 真实增长 |
|---|---:|---:|---:|---:|---:|---:|
| MU | {pct(mu['metrics']['return'])} | {pct(mu['metrics']['max_drawdown'])} | {pct(mu['real']['return'])} | {pct(mu['gate_gross'])} | {pct(mu['benchmark_return'])} | {mu['metrics']['return'] / mu['real']['return']:.2f}x |
| NBIS | {pct(nbis['metrics']['return'])} | {pct(nbis['metrics']['max_drawdown'])} | {pct(nbis['real']['return'])} | {pct(nbis['gate_gross'])} | {pct(nbis['benchmark_return'])} | {nbis['metrics']['return'] / nbis['real']['return']:.2f}x |
| INTC | {pct(intc['metrics']['return'])} | {pct(intc['metrics']['max_drawdown'])} | {pct(intc['real']['return'])} | {pct(intc['gate_gross'])} | {pct(intc['benchmark_return'])} | {intc['metrics']['return'] / intc['real']['return']:.2f}x |

## 解释

- MU 真实股票从 {money(mu['real']['start'])} 到 {money(mu['real']['end'])}，同期下跌 {pct(-abs(mu['real']['return'])) if mu['real']['return'] < 0 else pct(mu['real']['return'])}；策略为 {pct(mu['metrics']['return'])}，主要被6月高位加仓后的快速回撤打掉。
- NBIS 真实股票从 {money(nbis['real']['start'])} 到 {money(nbis['real']['end'])}，同期下跌 {pct(-abs(nbis['real']['return'])) if nbis['real']['return'] < 0 else pct(nbis['real']['return'])}；策略为 {pct(nbis['metrics']['return'])}。
- INTC 真实股票从 {money(intc['real']['start'])} 到 {money(intc['real']['end'])}，同期上涨 {pct(intc['real']['return'])}；策略为 {pct(intc['metrics']['return'])}，跑输真实增长和1倍持有。
- 这套80%目标规则适合从趋势早期开始持有。6月以后已经进入高位震荡/回撤阶段，继续用同样的追趋势加仓规则，容易在局部高点加仓后被组合底线止出。

## 成本

| 标的 | 手续费 | 滑点 | 资金费 | 交易数 |
|---|---:|---:|---:|---:|
| MU | {money(mu['metrics']['fees'])} | {money(mu['metrics']['slippage'])} | {money(mu['metrics']['funding'])} | {mu['metrics']['trades']} |
| NBIS | {money(nbis['metrics']['fees'])} | {money(nbis['metrics']['slippage'])} | {money(nbis['metrics']['funding'])} | {nbis['metrics']['trades']} |
| INTC | {money(intc['metrics']['fees'])} | {money(intc['metrics']['slippage'])} | {money(intc['metrics']['funding'])} | {intc['metrics']['trades']} |

## 规则

- 当前80%目标参数：15分钟入场，2.5倍15分钟ATR初始止损，最大名义仓位0.75倍，浮盈底线`loose`，加仓承压1.5倍前日ATR。
- 使用6月1日前数据预热EMA/ATR，只统计6月1日后的交易和收益。
- 手续费、滑点、资金费均计入。
"""
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write(report)

    print(json.dumps({
        "MU": {
            "strategy_return": mu["metrics"]["return"],
            "strategy_mdd": mu["metrics"]["max_drawdown"],
            "real_return": mu["real"]["return"],
            "gate_buyhold_return": mu["benchmark_return"],
        },
        "INTC": {
            "strategy_return": intc["metrics"]["return"],
            "strategy_mdd": intc["metrics"]["max_drawdown"],
            "real_return": intc["real"]["return"],
            "gate_buyhold_return": intc["benchmark_return"],
        },
        "NBIS": {
            "strategy_return": nbis["metrics"]["return"],
            "strategy_mdd": nbis["metrics"]["max_drawdown"],
            "real_return": nbis["real"]["return"],
            "gate_buyhold_return": nbis["benchmark_return"],
        },
        "report": REPORT_MD,
        "trades": TRADES_CSV,
    }, indent=2))


if __name__ == "__main__":
    main()
