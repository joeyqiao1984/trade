#!/usr/bin/env python3
"""Backtest the current MU-derived campaign rules on NBIS_USDT."""

from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone

import mu_3m_backtest as base


OUT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(OUT_DIR, "data")
TRADES_CSV = os.path.join(OUT_DIR, "nbis_rule_trades.csv")
EQUITY_CSV = os.path.join(OUT_DIR, "nbis_rule_equity.csv")
REPORT_MD = os.path.join(OUT_DIR, "nbis_rule_report.md")


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def money(value: float) -> str:
    return f"${value:,.2f}"


def load_nbis_bars(interval: str) -> list[base.Bar]:
    path = os.path.join(DATA_DIR, f"gate_nbis_{interval}_20260410_20260710.json")
    rows = json.load(open(path, encoding="utf-8"))
    return [
        base.Bar(int(r["t"]), float(r["o"]), float(r["h"]),
                 float(r["l"]), float(r["c"]), float(r["v"]))
        for r in rows
    ]


def load_nbis_funding() -> dict[int, float]:
    rows = json.load(open(os.path.join(DATA_DIR, "gate_nbis_funding.json"),
                          encoding="utf-8"))
    return {int(r["t"]): float(r["r"]) for r in rows}


def load_real_nbis_growth():
    payload = json.load(open(os.path.join(DATA_DIR, "nasdaq_nbis_daily.json"),
                             encoding="utf-8"))
    rows = list(reversed(payload["data"]["tradesTable"]["rows"]))

    def number(value: str) -> float:
        return float(value.replace("$", "").replace(",", ""))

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


def drawdown_detail(curve):
    peak_t, peak = curve[0]
    worst_t, worst_value, worst_dd, worst_peak_t, worst_peak = (
        curve[0][0], curve[0][1], 0.0, peak_t, peak
    )
    min_t, min_value = curve[0]
    for t, value in sorted(curve):
        if value > peak:
            peak_t, peak = t, value
        dd = value / peak - 1
        if dd < worst_dd:
            worst_t, worst_value, worst_dd = t, value, dd
            worst_peak_t, worst_peak = peak_t, peak
        if value < min_value:
            min_t, min_value = t, value
    return {
        "peak_t": worst_peak_t,
        "peak": worst_peak,
        "trough_t": worst_t,
        "trough": worst_value,
        "drawdown": worst_dd,
        "min_t": min_t,
        "min": min_value,
    }


def write_outputs(all_trades, curves, target80, dd15, real, gate_gross,
                  benchmark, benchmark_funding, target80_detail):
    fields = list(all_trades[0].keys()) if all_trades else ["strategy"]
    with open(TRADES_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(all_trades)

    with open(EQUITY_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["strategy", "timestamp_utc", "equity"])
        for strategy, curve in curves.items():
            for t, value in sorted(curve):
                writer.writerow([
                    strategy,
                    datetime.fromtimestamp(t, timezone.utc).isoformat(),
                    f"{value:.6f}",
                ])

    if target80_detail["min"] < base.INITIAL_EQUITY:
        principal_line = (
            f"这次回撤伤到本金；最低权益 {money(target80_detail['min'])} "
            f"低于初始 {money(base.INITIAL_EQUITY)}。"
        )
    else:
        principal_line = (
            f"这次回撤没有伤到本金；最低权益没有低于初始 "
            f"{money(base.INITIAL_EQUITY)}。"
        )

    report = f"""# NBIS_USDT 按当前规则回测

## 结论

| 口径 | 净收益率 | 期末权益 | 最大回撤 | 交易数 | 成本：手续费/滑点/资金费 |
|---|---:|---:|---:|---:|---:|
| 15分钟组合风险加仓版：80%目标参数 | **{pct(target80['return'])}** | **{money(target80['final_equity'])}** | {pct(target80['max_drawdown'])} | {target80['trades']} | {money(target80['fees'])} / {money(target80['slippage'])} / {money(target80['funding'])} |
| 15分钟组合风险加仓版：15%回撤约束参数 | {pct(dd15['return'])} | {money(dd15['final_equity'])} | {pct(dd15['max_drawdown'])} | {dd15['trades']} | {money(dd15['fees'])} / {money(dd15['slippage'])} / {money(dd15['funding'])} |
| Gate合约1倍买入持有 | {pct(benchmark / base.INITIAL_EQUITY - 1)} | {money(benchmark)} | 未计算 | 1 | 已计入 / 已计入 / {money(benchmark_funding)} |

## 真实 NBIS 股票增长对比

| 基准 | 期初 | 期末 | 区间增长 | 日收盘最大回撤 |
|---|---:|---:|---:|---:|
| Nasdaq NBIS 股票 | {money(real['start'])} | {money(real['end'])} | **{pct(real['return'])}** | {pct(real['max_drawdown'])} |
| Gate NBIS_USDT 合约价格未扣成本 | — | — | {pct(gate_gross)} | 未计算 |
| Gate NBIS_USDT 1倍持有扣成本 | — | — | {pct(benchmark / base.INITIAL_EQUITY - 1)} | 未计算 |
| 80%目标参数策略 | — | — | {pct(target80['return'])} | {pct(target80['max_drawdown'])} |

80%目标参数在 NBIS 上捕获真实股票涨幅的 {pct(target80['return'] / real['return'])}，捕获Gate合约1倍持有净收益的 {pct(target80['return'] / (benchmark / base.INITIAL_EQUITY - 1))}。

## 80%目标参数回撤性质

- 权益峰值：{money(target80_detail['peak'])}，{datetime.fromtimestamp(target80_detail['peak_t'], timezone.utc).isoformat()}
- 最大回撤谷值：{money(target80_detail['trough'])}，{datetime.fromtimestamp(target80_detail['trough_t'], timezone.utc).isoformat()}
- 从峰值回撤：{pct(target80_detail['drawdown'])}
- 谷值相对本金：{pct(target80_detail['trough'] / base.INITIAL_EQUITY - 1)}
- 最低权益：{money(target80_detail['min'])}

{principal_line}

## 规则参数

- 标的：Gate `NBIS_USDT` 股票永续合约。
- 评价区间：2026-04-10 00:00 UTC 至 2026-07-10 00:00 UTC；Gate合约第一根K线为2026-04-29 05:00 UTC，策略实际从合约上市后开始。
- 交易周期：15分钟K线。
- 当前80%目标参数：最大名义仓位0.75倍，初始止损2.5倍15分钟ATR，浮盈底线`loose`，加仓承压1.5倍前日ATR。
- 保守版本参数：最大名义仓位0.2525倍，初始止损2.5倍15分钟ATR，浮盈底线`balanced`，加仓承压1倍前日ATR。
- 数量步长：按 `NBIS_USDT` 合约 `quanto_multiplier=0.01` 处理。
- 手续费、滑点、资金费均计入。
"""
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write(report)


def main():
    # NBIS_USDT is integer-contract only with quanto_multiplier=0.01.
    base.CONTRACT_UNIT = 0.01

    bars15 = load_nbis_bars("15m")
    funding = load_nbis_funding()
    session15 = base.prepare_session_bars(bars15)
    days15 = base.aggregate_days(session15)

    target80_eq, target80_trades, target80_curve, _ = (
        base.backtest_campaign_risk_pyramiding(
            session15, bars15, days15, funding,
            adverse_atr=1.50,
            min_add_notional_pct=0.05,
            floor_style="loose",
            max_notional_multiple=0.75,
            interval_minutes=15,
            label_suffix="_nbis_15m_target80",
            initial_stop_atr_mult=2.5,
        )
    )
    dd15_eq, dd15_trades, dd15_curve, _ = (
        base.backtest_campaign_risk_pyramiding(
            session15, bars15, days15, funding,
            adverse_atr=1.00,
            min_add_notional_pct=0.05,
            floor_style="balanced",
            max_notional_multiple=0.2525,
            interval_minutes=15,
            label_suffix="_nbis_15m_dd15",
            initial_stop_atr_mult=2.5,
        )
    )

    target80 = base.metrics(target80_eq, target80_trades, target80_curve)
    dd15 = base.metrics(dd15_eq, dd15_trades, dd15_curve)
    real = load_real_nbis_growth()
    eval_days = [d for d in days15 if base.START <= d.t < base.END]
    gate_gross = eval_days[-1].c / eval_days[0].o - 1
    benchmark, benchmark_funding = base.buy_hold(days15, bars15, funding)

    write_outputs(
        target80_trades + dd15_trades,
        {
            "nbis_15m_target80": target80_curve,
            "nbis_15m_dd15": dd15_curve,
        },
        target80,
        dd15,
        real,
        gate_gross,
        benchmark,
        benchmark_funding,
        drawdown_detail(target80_curve),
    )

    print(json.dumps({
        "target80": target80,
        "dd15": dd15,
        "real_nbis_return": real["return"],
        "gate_buy_hold_return": benchmark / base.INITIAL_EQUITY - 1,
        "report": REPORT_MD,
    }, indent=2))


if __name__ == "__main__":
    main()
