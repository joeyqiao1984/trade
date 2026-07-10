#!/usr/bin/env python3
"""Fine-interval entry diagnostics for MU_USDT opening-breakout setups."""

from __future__ import annotations

import json
import math
from collections import defaultdict, deque
from datetime import datetime, timezone
from statistics import median

import mu_3m_backtest as base


DATASETS = [
    {
        "label": "15m_full",
        "path": "backtests/data/gate_mu_15m_20260410_20260710.json",
        "minutes": 15,
        "opening_bars": 4,
        "breakout_end_bar": 16,
        "volume_lookback": 40,
        "same_window_retest_bars": 6,
    },
    {
        "label": "5m_recent",
        "path": "backtests/data/gate_mu_5m_recent_20260605_20260710.json",
        "minutes": 5,
        "opening_bars": 12,
        "breakout_end_bar": 48,
        "volume_lookback": 120,
        "same_window_retest_bars": 18,
    },
]


def load_json_bars(path: str) -> list[base.Bar]:
    rows = json.load(open(path, encoding="utf-8"))
    return [
        base.Bar(int(r["t"]), float(r["o"]), float(r["h"]), float(r["l"]),
                 float(r["c"]), float(r["v"]))
        for r in rows
    ]


def prepare_bars(path: str) -> list[base.Bar]:
    bars = [b for b in load_json_bars(path) if base.is_us_session_bar(b)]
    closes = [b.c for b in bars]
    for b, e20, e50, atr in zip(
        bars, base.ema(closes, 20), base.ema(closes, 50), base.rolling_atr(bars)
    ):
        b.ema20, b.ema50, b.atr14 = e20, e50, atr
    return bars


def analyze_dataset(config: dict) -> dict:
    bars = prepare_bars(config["path"])
    by_date = defaultdict(list)
    for bar in bars:
        date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
        by_date[date].append(bar)

    volume_history = deque(maxlen=config["volume_lookback"])
    records = []
    for date in sorted(by_date):
        day = sorted(by_date[date], key=lambda b: b.t)
        if len(day) < config["breakout_end_bar"] + 2:
            continue

        opening_high = max(b.h for b in day[:config["opening_bars"]])
        cumulative_pv = cumulative_v = 0.0
        breakout_index = None
        breakout_atr = None
        vwap_by_i = []

        for i, bar in enumerate(day):
            typical = (bar.h + bar.l + bar.c) / 3
            cumulative_pv += typical * bar.v
            cumulative_v += bar.v
            vwap = cumulative_pv / cumulative_v if cumulative_v else bar.c
            vwap_by_i.append(vwap)
            prior_median = median(volume_history) if volume_history else math.inf
            volume_ready = len(volume_history) >= max(20, config["volume_lookback"] // 4)

            if (i >= config["opening_bars"]
                    and i <= config["breakout_end_bar"]
                    and breakout_index is None
                    and bar.c > opening_high
                    and bar.c > vwap
                    and bar.ema20 > bar.ema50
                    and (not volume_ready or bar.v > 1.5 * prior_median)):
                breakout_index = i
                breakout_atr = bar.atr14

            volume_history.append(bar.v)

        if breakout_index is None:
            continue

        retest_n = None
        for j in range(breakout_index + 1, len(day) - 1):
            retest = day[j]
            if retest.l <= opening_high + 0.25 * breakout_atr and retest.c > opening_high:
                retest_n = j - breakout_index
                break

        chase_window = config["same_window_retest_bars"]
        hold_for_chase = False
        if breakout_index + chase_window < len(day):
            hold_for_chase = all(
                day[k].c > day[breakout_index].c and day[k].c > vwap_by_i[k]
                for k in range(breakout_index + 1, breakout_index + chase_window + 1)
            )

        records.append({
            "date": date,
            "breakout_utc": datetime.fromtimestamp(
                day[breakout_index].t, timezone.utc).strftime("%H:%M"),
            "retest_n": retest_n,
            "hold_for_chase": hold_for_chase,
            "breakout_close": day[breakout_index].c,
        })

    same_window = config["same_window_retest_bars"]
    quick = [r for r in records if r["retest_n"] is not None and r["retest_n"] <= same_window]
    no_quick = [r for r in records if r["retest_n"] is None or r["retest_n"] > same_window]
    chase = [r for r in no_quick if r["hold_for_chase"]]
    return {
        "label": config["label"],
        "minutes": config["minutes"],
        "session_days": len(by_date),
        "breakouts": len(records),
        "same_window_bars": same_window,
        "same_window_retests": len(quick),
        "no_same_window_retests": len(no_quick),
        "chase_candidates": len(chase),
        "records": records,
    }


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def main():
    for config in DATASETS:
        result = analyze_dataset(config)
        breakouts = result["breakouts"] or 1
        print(result["label"])
        print("  session_days:", result["session_days"])
        print("  breakouts:", result["breakouts"],
              pct(result["breakouts"] / result["session_days"]))
        print("  same_window_retests:",
              result["same_window_retests"], pct(result["same_window_retests"] / breakouts))
        print("  no_same_window_retests:",
              result["no_same_window_retests"], pct(result["no_same_window_retests"] / breakouts))
        print("  chase_candidates:", result["chase_candidates"])
        for row in result["records"]:
            print("   ", row["date"], row["breakout_utc"],
                  "retest_n=", row["retest_n"],
                  "hold_for_chase=", row["hold_for_chase"],
                  "breakout_close=", f"{row['breakout_close']:.2f}")


if __name__ == "__main__":
    main()
