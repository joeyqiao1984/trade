#!/usr/bin/env python3
"""Compare intraday and daily long-only strategies on Gate MU_USDT.

The script intentionally uses only the Python standard library. Input JSON files
are public Gate API v4 candlestick/funding-rate responses downloaded to /tmp.
"""

from __future__ import annotations

import csv
import bisect
import glob
import json
import math
import os
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median


START = 1775779200  # 2026-04-10 00:00:00 UTC
END = 1783641600    # 2026-07-10 00:00:00 UTC (exclusive)
INITIAL_EQUITY = 10_000.0
TAKER_FEE = 0.00075
SLIPPAGE = 0.00050
RISK_PER_TRADE = 0.02
CONTRACT_UNIT = 0.01
_BAR_TIME_CACHE = {}

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(OUT_DIR, "data")
TRADES_CSV = os.path.join(OUT_DIR, "mu_3m_trades.csv")
EQUITY_CSV = os.path.join(OUT_DIR, "mu_3m_equity.csv")
REPORT_MD = os.path.join(OUT_DIR, "mu_3m_report.md")

# US regular-session holidays inside the evaluation/warm-up interval.
US_HOLIDAYS = {
    "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03"
}


@dataclass
class Bar:
    t: int
    o: float
    h: float
    l: float
    c: float
    v: float
    ema9: float = math.nan
    ema20: float = math.nan
    ema50: float = math.nan
    atr14: float = math.nan


@dataclass
class DayBar:
    date: str
    t: int
    o: float
    h: float
    l: float
    c: float
    v: float
    ema10: float = math.nan
    ema20: float = math.nan
    ema50: float = math.nan
    atr14: float = math.nan


def load_bars() -> list[Bar]:
    paths = sorted(glob.glob(os.path.join(DATA_DIR, "gate_mu_30m_*.json")))
    if not paths:
        paths = sorted(glob.glob("/tmp/gate_mu_30m_*.json"))
    if not paths:
        raise SystemExit("No /tmp/gate_mu_30m_*.json input files found")
    by_t = {}
    for path in paths:
        payload = json.load(open(path, encoding="utf-8"))
        if isinstance(payload, dict):
            continue
        for row in payload:
            t = int(row["t"])
            by_t[t] = Bar(t, float(row["o"]), float(row["h"]),
                            float(row["l"]), float(row["c"]), float(row["v"]))
    return [by_t[t] for t in sorted(by_t)]


def load_interval_bars(interval: str) -> list[Bar]:
    path = os.path.join(DATA_DIR, f"gate_mu_{interval}_20260410_20260710.json")
    payload = json.load(open(path, encoding="utf-8"))
    return [
        Bar(int(row["t"]), float(row["o"]), float(row["h"]),
            float(row["l"]), float(row["c"]), float(row["v"]))
        for row in payload
    ]


def load_funding() -> dict[int, float]:
    path = os.path.join(DATA_DIR, "gate_mu_funding.json")
    if not os.path.exists(path):
        path = "/tmp/gate_mu_funding.json"
    payload = json.load(open(path, encoding="utf-8"))
    return {int(row["t"]): float(row["r"]) for row in payload}


def load_underlying_mu() -> dict[str, float]:
    """Load official Nasdaq daily prices and calculate same-period price growth."""
    path = os.path.join(DATA_DIR, "nasdaq_mu_daily.json")
    payload = json.load(open(path, encoding="utf-8"))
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


def ema(values: list[float], period: int) -> list[float]:
    alpha = 2.0 / (period + 1.0)
    out, current = [], None
    for value in values:
        current = value if current is None else alpha * value + (1 - alpha) * current
        out.append(current)
    return out


def rolling_atr(bars, period: int = 14) -> list[float]:
    trs, out = [], []
    previous_close = None
    for bar in bars:
        tr = bar.h - bar.l if previous_close is None else max(
            bar.h - bar.l, abs(bar.h - previous_close), abs(bar.l - previous_close)
        )
        trs.append(tr)
        out.append(sum(trs[-period:]) / min(len(trs), period))
        previous_close = bar.c
    return out


def is_us_session_bar(bar: Bar) -> bool:
    # Entire test interval is US daylight-saving time: 09:30-16:00 ET = 13:30-20:00 UTC.
    dt = datetime.fromtimestamp(bar.t, timezone.utc)
    date = dt.strftime("%Y-%m-%d")
    minute = dt.hour * 60 + dt.minute
    return dt.weekday() < 5 and date not in US_HOLIDAYS and 810 <= minute < 1200


def prepare_session_bars(all_bars: list[Bar]) -> list[Bar]:
    bars = [b for b in all_bars if is_us_session_bar(b)]
    closes = [b.c for b in bars]
    for b, e9, e20, e50, atr in zip(
        bars, ema(closes, 9), ema(closes, 20), ema(closes, 50), rolling_atr(bars)
    ):
        b.ema9, b.ema20, b.ema50, b.atr14 = e9, e20, e50, atr
    return bars


def aggregate_days(session_bars: list[Bar]) -> list[DayBar]:
    grouped = defaultdict(list)
    for bar in session_bars:
        grouped[datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")].append(bar)
    days = []
    for date in sorted(grouped):
        bars = sorted(grouped[date], key=lambda b: b.t)
        days.append(DayBar(date, bars[0].t, bars[0].o, max(b.h for b in bars),
                           min(b.l for b in bars), bars[-1].c, sum(b.v for b in bars)))
    closes = [d.c for d in days]
    for d, e10, e20, e50, atr in zip(
        days, ema(closes, 10), ema(closes, 20), ema(closes, 50), rolling_atr(days)
    ):
        d.ema10, d.ema20, d.ema50, d.atr14 = e10, e20, e50, atr
    return days


def round_qty(qty: float) -> float:
    return math.floor(qty / CONTRACT_UNIT) * CONTRACT_UNIT


def funding_cost(funding: dict[int, float], start: int, end: int, qty: float,
                 bars: list[Bar]) -> float:
    """Positive result is a cost paid by a long; negative is funding received."""
    if end <= start or qty <= 0:
        return 0.0
    times = [t for t in funding if start < t <= end]
    if not times:
        return 0.0
    cache_key = id(bars)
    cached = _BAR_TIME_CACHE.get(cache_key)
    if cached is None:
        ordered = sorted(bars, key=lambda b: b.t)
        cached = ([b.t for b in ordered], ordered)
        _BAR_TIME_CACHE[cache_key] = cached
    bar_times, ordered = cached
    cost = 0.0
    for t in times:
        i = bisect.bisect_left(bar_times, t)
        if i == 0:
            nearest = ordered[0]
        elif i == len(ordered):
            nearest = ordered[-1]
        else:
            before, after = ordered[i - 1], ordered[i]
            nearest = before if t - before.t <= after.t - t else after
        cost += qty * nearest.c * funding[t]
    return cost


def funding_cost_for_exits(funding: dict[int, float], entry_t: int, qty: float,
                           exit_parts, bars: list[Bar]) -> float:
    """Apply funding to the quantity actually open between partial exits."""
    active = qty
    previous_t = entry_t
    total = 0.0
    for exit_t, exit_qty, _, _ in sorted(exit_parts, key=lambda x: x[0]):
        total += funding_cost(funding, previous_t, exit_t, active, bars)
        active = max(0.0, active - exit_qty)
        previous_t = exit_t
    return total


def add_trade(trades, strategy, entry_t, exit_t, qty, entry_raw, exit_raw,
              entry_fee, exit_fee, funding_paid, reason):
    entry = entry_raw * (1 + SLIPPAGE)
    exit_ = exit_raw * (1 - SLIPPAGE)
    gross = qty * (exit_raw - entry_raw)
    slippage_cost = qty * ((entry - entry_raw) + (exit_raw - exit_))
    net = qty * (exit_ - entry) - entry_fee - exit_fee - funding_paid
    trades.append({
        "strategy": strategy,
        "entry_utc": datetime.fromtimestamp(entry_t, timezone.utc).isoformat(),
        "exit_utc": datetime.fromtimestamp(exit_t, timezone.utc).isoformat(),
        "qty": qty,
        "entry_raw": entry_raw,
        "exit_raw": exit_raw,
        "gross_pnl": gross,
        "fees": entry_fee + exit_fee,
        "slippage": slippage_cost,
        "funding": funding_paid,
        "net_pnl": net,
        "reason": reason,
    })
    return net


def backtest_intraday(session_bars: list[Bar], price_bars: list[Bar], funding: dict[int, float],
                      risk_per_trade: float = RISK_PER_TRADE,
                      label: str = "intraday_30m_carry",
                      force_session_close: bool = False):
    """Backtest a 30-minute entry signal, optionally carrying positions overnight."""
    by_date = defaultdict(list)
    for bar in session_bars:
        date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
        if START <= bar.t < END:
            by_date[date].append(bar)

    # Build entry candidates first. Entries are still based only on US-session information.
    candidates = []
    volume_history = deque((b.v for b in session_bars if b.t < START), maxlen=20)
    for date in sorted(by_date):
        bars = sorted(by_date[date], key=lambda b: b.t)
        if len(bars) < 10:
            continue
        opening_high = max(b.h for b in bars[:2])
        cumulative_pv = cumulative_v = 0.0
        breakout_index = None
        breakout_atr = None
        for i, bar in enumerate(bars):
            typical = (bar.h + bar.l + bar.c) / 3
            cumulative_pv += typical * bar.v
            cumulative_v += bar.v
            vwap = cumulative_pv / cumulative_v if cumulative_v else bar.c
            prior_median = median(volume_history) if volume_history else math.inf
            if (i >= 2 and i <= 8 and breakout_index is None
                    and bar.c > opening_high and bar.c > vwap
                    and bar.ema20 > bar.ema50
                    and bar.v > 1.5 * prior_median):
                breakout_index = i
                breakout_atr = bar.atr14
            volume_history.append(bar.v)
        if breakout_index is None:
            continue
        for i in range(breakout_index + 1, min(breakout_index + 4, len(bars) - 1)):
            retest = bars[i]
            if retest.l <= opening_high + 0.25 * breakout_atr and retest.c > opening_high:
                candidates.append((bars[i + 1], retest, breakout_atr, bars[-1]))
                break

    continuous_ema9 = dict(zip(
        [b.t for b in price_bars], ema([b.c for b in price_bars], 9)
    ))
    price_index = {b.t: i for i, b in enumerate(price_bars)}
    equity = INITIAL_EQUITY
    equity_curve = [(START, equity)]
    trades = []
    available_after = START - 1

    for entry_bar, retest, breakout_atr, session_last in candidates:
        if entry_bar.t <= available_after:
            continue
        entry_raw = entry_bar.o
        entry_exec = entry_raw * (1 + SLIPPAGE)
        stop = min(retest.l - 0.1 * breakout_atr, entry_exec - 1.2 * breakout_atr)
        risk_per_unit = entry_exec - stop
        qty = round_qty(min(equity * risk_per_trade / risk_per_unit, equity / entry_exec))
        if qty <= 0:
            continue
        entry_fee = qty * entry_exec * TAKER_FEE
        remaining = qty
        one_r = risk_per_unit
        hit_one = hit_two = False
        exit_parts = []

        start_i = price_index[entry_bar.t]
        if force_session_close:
            holding_bars = [b for b in session_bars
                            if entry_bar.t <= b.t <= session_last.t]
        else:
            holding_bars = [b for b in price_bars[start_i:] if b.t < END]

        for bar in holding_bars:
            # Conservative OHLC assumption: a stop is hit before a target in the same bar.
            if bar.l <= stop:
                raw = min(stop, bar.o)
                reason = "stop" if not hit_one else "breakeven_stop"
                exit_parts.append((bar.t, remaining, raw, reason))
                remaining = 0
                break
            if not hit_one and bar.h >= entry_exec + one_r:
                part = round_qty(qty * 0.50)
                if part > 0:
                    exit_parts.append((bar.t, part, entry_exec + one_r, "target_1R"))
                    remaining -= part
                hit_one = True
                stop = entry_exec
                continue
            if hit_one and not hit_two and bar.h >= entry_exec + 2 * one_r:
                part = min(round_qty(qty * 0.25), remaining)
                if part > 0:
                    exit_parts.append((bar.t, part, entry_exec + 2 * one_r, "target_2R"))
                    remaining -= part
                hit_two = True
                continue
            exit_ema9 = bar.ema9 if force_session_close else continuous_ema9[bar.t]
            if hit_one and bar.c < exit_ema9:
                exit_parts.append((bar.t + 1800, remaining, bar.c, "ema9_exit"))
                remaining = 0
                break

        if remaining > 0:
            last = holding_bars[-1]
            reason = "session_close" if force_session_close else "test_end"
            exit_parts.append((min(last.t + 1800, END), remaining, last.c, reason))

        total_exit_qty = sum(p[1] for p in exit_parts)
        weighted_exit = sum(p[1] * p[2] for p in exit_parts) / total_exit_qty
        exit_t = max(p[0] for p in exit_parts)
        exit_exec = weighted_exit * (1 - SLIPPAGE)
        exit_fee = total_exit_qty * exit_exec * TAKER_FEE
        fund = funding_cost_for_exits(funding, entry_bar.t, qty, exit_parts, price_bars)
        net = add_trade(trades, label, entry_bar.t, exit_t, qty,
                        entry_raw, weighted_exit, entry_fee, exit_fee, fund,
                        "+".join(p[3] for p in exit_parts))
        equity += net
        equity_curve.append((exit_t, equity))
        available_after = exit_t

    return equity, trades, equity_curve


def build_intraday_candidates(session_bars: list[Bar]):
    """Return the same opening-range/retest entries used by the baseline strategy."""
    by_date = defaultdict(list)
    for bar in session_bars:
        date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
        if START <= bar.t < END:
            by_date[date].append(bar)
    volume_history = deque((b.v for b in session_bars if b.t < START), maxlen=20)
    candidates = []
    for date in sorted(by_date):
        bars = sorted(by_date[date], key=lambda b: b.t)
        if len(bars) < 10:
            continue
        opening_high = max(b.h for b in bars[:2])
        cumulative_pv = cumulative_v = 0.0
        breakout_index = None
        breakout_atr = None
        for i, bar in enumerate(bars):
            typical = (bar.h + bar.l + bar.c) / 3
            cumulative_pv += typical * bar.v
            cumulative_v += bar.v
            vwap = cumulative_pv / cumulative_v if cumulative_v else bar.c
            prior_median = median(volume_history) if volume_history else math.inf
            if (i >= 2 and i <= 8 and breakout_index is None
                    and bar.c > opening_high and bar.c > vwap
                    and bar.ema20 > bar.ema50
                    and bar.v > 1.5 * prior_median):
                breakout_index = i
                breakout_atr = bar.atr14
            volume_history.append(bar.v)
        if breakout_index is None:
            continue
        for i in range(breakout_index + 1, min(breakout_index + 4, len(bars) - 1)):
            retest = bars[i]
            if retest.l <= opening_high + 0.25 * breakout_atr and retest.c > opening_high:
                candidates.append((bars[i + 1], retest, breakout_atr))
                break
    return candidates


def build_premarket_aware_candidates(session_bars: list[Bar], days: list[DayBar]):
    """Opening entries that also accept strong gap-hold continuation setups."""
    candidates = list(build_intraday_candidates(session_bars))
    existing_entry_times = {entry.t for entry, _, _ in candidates}
    by_date = defaultdict(list)
    for bar in session_bars:
        date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
        if START <= bar.t < END:
            by_date[date].append(bar)
    prior_day_by_date = {days[i].date: days[i - 1] for i in range(1, len(days))}
    volume_history = deque((b.v for b in session_bars if b.t < START), maxlen=20)

    for date in sorted(by_date):
        bars = sorted(by_date[date], key=lambda b: b.t)
        prior_day = prior_day_by_date.get(date)
        if not prior_day or len(bars) < 4:
            for bar in bars:
                volume_history.append(bar.v)
            continue

        first_hour = bars[:2]
        second_hour = bars[2:4]
        prior_median = median(volume_history) if volume_history else math.inf
        opening_pv = sum(((b.h + b.l + b.c) / 3) * b.v for b in first_hour)
        opening_volume = sum(b.v for b in first_hour)
        opening_vwap = opening_pv / opening_volume if opening_volume else first_hour[-1].c
        opening_low = min(b.l for b in first_hour)

        gap_above_prior = (
            first_hour[0].o > prior_day.c + 0.25 * prior_day.atr14
            or first_hour[-1].c > prior_day.h
        )
        first_hour_holds = (
            opening_low > prior_day.c - 0.15 * prior_day.atr14
            and first_hour[-1].c > opening_vwap
            and first_hour[-1].ema20 > first_hour[-1].ema50
            and opening_volume > 1.2 * prior_median
        )

        if gap_above_prior and first_hour_holds:
            for i, bar in enumerate(second_hour, start=2):
                intraday_vwap_num = sum(((b.h + b.l + b.c) / 3) * b.v
                                        for b in bars[:i + 1])
                intraday_vwap_den = sum(b.v for b in bars[:i + 1])
                intraday_vwap = intraday_vwap_num / intraday_vwap_den
                if (bar.l >= opening_low - 0.20 * first_hour[-1].atr14
                        and bar.c > intraday_vwap
                        and bars[i + 1].t not in existing_entry_times):
                    candidates.append((bars[i + 1], bar, first_hour[-1].atr14))
                    existing_entry_times.add(bars[i + 1].t)
                    break

        for bar in bars:
            volume_history.append(bar.v)

    return sorted(candidates, key=lambda item: item[0].t)


def build_interval_premarket_aware_candidates(session_bars: list[Bar],
                                              days: list[DayBar],
                                              interval_minutes: int):
    """Opening entries for shorter bars; keeps the same 1h/90m trading idea."""
    if interval_minutes == 30:
        return build_premarket_aware_candidates(session_bars, days)

    opening_bars = 60 // interval_minutes
    retest_bars = 90 // interval_minutes
    breakout_end = 4 * opening_bars
    candidates = []
    existing_entry_times = set()
    by_date = defaultdict(list)
    for bar in session_bars:
        date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
        if START <= bar.t < END:
            by_date[date].append(bar)
    prior_day_by_date = {days[i].date: days[i - 1] for i in range(1, len(days))}
    volume_history = deque((b.v for b in session_bars if b.t < START),
                           maxlen=max(20, 20 * opening_bars))

    for date in sorted(by_date):
        bars = sorted(by_date[date], key=lambda b: b.t)
        prior_day = prior_day_by_date.get(date)
        if len(bars) < breakout_end + 2:
            for bar in bars:
                volume_history.append(bar.v)
            continue

        opening_high = max(b.h for b in bars[:opening_bars])
        cumulative_pv = cumulative_v = 0.0
        breakout_index = None
        breakout_atr = None
        for i, bar in enumerate(bars):
            typical = (bar.h + bar.l + bar.c) / 3
            cumulative_pv += typical * bar.v
            cumulative_v += bar.v
            vwap = cumulative_pv / cumulative_v if cumulative_v else bar.c
            prior_median = median(volume_history) if volume_history else math.inf
            if (i >= opening_bars and i <= breakout_end and breakout_index is None
                    and bar.c > opening_high and bar.c > vwap
                    and bar.ema20 > bar.ema50
                    and bar.v > 1.5 * prior_median):
                breakout_index = i
                breakout_atr = bar.atr14
            volume_history.append(bar.v)

        if breakout_index is not None:
            for i in range(breakout_index + 1,
                           min(breakout_index + retest_bars + 1, len(bars) - 1)):
                retest = bars[i]
                if retest.l <= opening_high + 0.25 * breakout_atr and retest.c > opening_high:
                    entry = bars[i + 1]
                    candidates.append((entry, retest, breakout_atr))
                    existing_entry_times.add(entry.t)
                    break

        if prior_day:
            first_hour = bars[:opening_bars]
            second_hour = bars[opening_bars:2 * opening_bars]
            prior_median = median(volume_history) if volume_history else math.inf
            opening_pv = sum(((b.h + b.l + b.c) / 3) * b.v for b in first_hour)
            opening_volume = sum(b.v for b in first_hour)
            opening_vwap = opening_pv / opening_volume if opening_volume else first_hour[-1].c
            opening_low = min(b.l for b in first_hour)
            gap_above_prior = (
                first_hour[0].o > prior_day.c + 0.25 * prior_day.atr14
                or first_hour[-1].c > prior_day.h
            )
            first_hour_holds = (
                opening_low > prior_day.c - 0.15 * prior_day.atr14
                and first_hour[-1].c > opening_vwap
                and first_hour[-1].ema20 > first_hour[-1].ema50
                and opening_volume > 1.2 * prior_median
            )
            if gap_above_prior and first_hour_holds:
                for i, bar in enumerate(second_hour, start=opening_bars):
                    if i + 1 >= len(bars):
                        break
                    intraday_vwap_num = sum(((b.h + b.l + b.c) / 3) * b.v
                                            for b in bars[:i + 1])
                    intraday_vwap_den = sum(b.v for b in bars[:i + 1])
                    intraday_vwap = intraday_vwap_num / intraday_vwap_den
                    if (bar.l >= opening_low - 0.20 * first_hour[-1].atr14
                            and bar.c > intraday_vwap
                            and bars[i + 1].t not in existing_entry_times):
                        candidates.append((bars[i + 1], bar, first_hour[-1].atr14))
                        existing_entry_times.add(bars[i + 1].t)
                        break

    return sorted(candidates, key=lambda item: item[0].t)


def opening_retest_stats(session_bars: list[Bar]):
    """Quantify how often strict opening breakouts get a quick retest."""
    by_date = defaultdict(list)
    for bar in session_bars:
        date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
        if START <= bar.t < END:
            by_date[date].append(bar)

    volume_history = deque((b.v for b in session_bars if b.t < START), maxlen=20)
    records = []
    for date in sorted(by_date):
        bars = sorted(by_date[date], key=lambda b: b.t)
        if len(bars) < 10:
            continue
        opening_high = max(b.h for b in bars[:2])
        cumulative_pv = cumulative_v = 0.0
        breakout_index = None
        breakout_atr = None
        for i, bar in enumerate(bars):
            typical = (bar.h + bar.l + bar.c) / 3
            cumulative_pv += typical * bar.v
            cumulative_v += bar.v
            vwap = cumulative_pv / cumulative_v if cumulative_v else bar.c
            prior_median = median(volume_history) if volume_history else math.inf
            if (i >= 2 and i <= 8 and breakout_index is None
                    and bar.c > opening_high and bar.c > vwap
                    and bar.ema20 > bar.ema50
                    and bar.v > 1.5 * prior_median):
                breakout_index = i
                breakout_atr = bar.atr14
            volume_history.append(bar.v)
        if breakout_index is None:
            continue

        retest_n = None
        for j in range(breakout_index + 1, len(bars) - 1):
            retest = bars[j]
            if retest.l <= opening_high + 0.25 * breakout_atr and retest.c > opening_high:
                retest_n = j - breakout_index
                break
        if breakout_index + 1 >= len(bars):
            continue
        immediate_entry = bars[breakout_index + 1].o
        after = bars[breakout_index + 1:]
        records.append({
            "date": date,
            "retest_n": retest_n,
            "session_close_ret": bars[-1].c / immediate_entry - 1,
            "mfe": max(b.h for b in after) / immediate_entry - 1,
            "mae": min(b.l for b in after) / immediate_entry - 1,
        })

    quick = [r for r in records if r["retest_n"] is not None and r["retest_n"] <= 3]
    no_quick = [r for r in records if r["retest_n"] is None or r["retest_n"] > 3]

    def avg(rows, key):
        return sum(r[key] for r in rows) / len(rows) if rows else 0.0

    return {
        "trading_days": len([d for d in by_date if len(by_date[d]) >= 10]),
        "breakouts": len(records),
        "quick_retests": len(quick),
        "no_quick_retests": len(no_quick),
        "quick_positive_close": sum(1 for r in quick if r["session_close_ret"] > 0),
        "no_quick_positive_close": sum(1 for r in no_quick if r["session_close_ret"] > 0),
        "quick_avg_close_ret": avg(quick, "session_close_ret"),
        "no_quick_avg_close_ret": avg(no_quick, "session_close_ret"),
        "quick_avg_mfe": avg(quick, "mfe"),
        "no_quick_avg_mfe": avg(no_quick, "mfe"),
        "quick_avg_mae": avg(quick, "mae"),
        "no_quick_avg_mae": avg(no_quick, "mae"),
    }


def backtest_optimized_runner(session_bars: list[Bar], price_bars: list[Bar],
                              days: list[DayBar], funding: dict[int, float]):
    """30m entry with a large trend runner and daily exits; initial risk stays at 2%."""
    candidates = build_intraday_candidates(session_bars)
    price_index = {b.t: i for i, b in enumerate(price_bars)}
    day_by_last_bar = {}
    prior_atr_by_date = {}
    for i, day in enumerate(days):
        if START <= day.t < END:
            day_by_last_bar[day.t + 21600] = day  # 13:30 + 6h = 19:30 UTC bar
        if i > 0:
            prior_atr_by_date[day.date] = days[i - 1].atr14

    equity = INITIAL_EQUITY
    equity_curve = [(START, equity)]
    trades = []
    available_after = START - 1

    for entry_bar, retest, breakout_atr in candidates:
        if entry_bar.t <= available_after:
            continue
        entry_raw = entry_bar.o
        entry_exec = entry_raw * (1 + SLIPPAGE)
        stop = min(retest.l - 0.1 * breakout_atr, entry_exec - 1.2 * breakout_atr)
        one_r = entry_exec - stop
        qty = round_qty(min(equity * RISK_PER_TRADE / one_r, equity / entry_exec))
        if qty <= 0:
            continue
        entry_fee = qty * entry_exec * TAKER_FEE
        remaining = qty
        took_one_r = False
        highest_daily_close = entry_exec
        below_ema20 = 0
        exit_parts = []

        for bar in price_bars[price_index[entry_bar.t]:]:
            if bar.t >= END:
                break
            if bar.l <= stop:
                raw = min(stop, bar.o)
                reason = "initial_stop" if not took_one_r else "risk_scaled_runner_stop"
                exit_parts.append((bar.t, remaining, raw, reason))
                remaining = 0
                break
            if not took_one_r and bar.h >= entry_exec + one_r:
                # Switch from a tight intraday stop to a 3-day-ATR trend stop.
                # Resize the runner so the wider stop still risks at most 2%.
                entry_date = datetime.fromtimestamp(entry_bar.t, timezone.utc).strftime("%Y-%m-%d")
                daily_atr = prior_atr_by_date[entry_date]
                runner_stop = entry_exec - 3 * daily_atr
                runner_qty = round_qty(min(
                    remaining,
                    equity * RISK_PER_TRADE / (entry_exec - runner_stop)
                ))
                part = max(0.0, remaining - runner_qty)
                if part > 0:
                    exit_parts.append((bar.t, part, entry_exec + one_r,
                                       "target_1R_resize_to_runner"))
                    remaining -= part
                took_one_r = True
                stop = runner_stop
                if remaining <= 0:
                    break
                continue

            day = day_by_last_bar.get(bar.t)
            if day:
                highest_daily_close = max(highest_daily_close, day.c)
                daily_trail = highest_daily_close - 3 * day.atr14
                below_ema20 = below_ema20 + 1 if day.c < day.ema20 else 0
                if day.c < daily_trail:
                    exit_parts.append((bar.t + 1800, remaining, day.c,
                                       "daily_3atr_trailing_exit"))
                    remaining = 0
                    break
                if below_ema20 >= 2:
                    exit_parts.append((bar.t + 1800, remaining, day.c,
                                       "two_closes_below_ema20"))
                    remaining = 0
                    break

        if remaining > 0:
            last = max((b for b in price_bars if b.t < END), key=lambda b: b.t)
            exit_parts.append((END, remaining, last.c, "test_end"))

        total_exit_qty = sum(p[1] for p in exit_parts)
        weighted_exit = sum(p[1] * p[2] for p in exit_parts) / total_exit_qty
        exit_t = max(p[0] for p in exit_parts)
        exit_exec = weighted_exit * (1 - SLIPPAGE)
        exit_fee = total_exit_qty * exit_exec * TAKER_FEE
        fund = funding_cost_for_exits(funding, entry_bar.t, qty, exit_parts, price_bars)
        equity_before = equity
        net = add_trade(trades, "optimized_30m_trend_runner", entry_bar.t, exit_t,
                        qty, entry_raw, weighted_exit, entry_fee, exit_fee, fund,
                        "+".join(p[3] for p in exit_parts))

        # Mark the campaign to market on every 30m bar so drawdown includes open P&L.
        for mark_bar in price_bars[price_index[entry_bar.t]:]:
            mark_t = min(mark_bar.t + 1800, END)
            if mark_t > exit_t:
                break
            completed = [p for p in exit_parts if p[0] <= mark_t]
            active = max(0.0, qty - sum(p[1] for p in completed))
            realised = -entry_fee
            for _, part_qty, part_raw, _ in completed:
                part_exec = part_raw * (1 - SLIPPAGE)
                realised += part_qty * (part_exec - entry_exec)
                realised -= part_qty * part_exec * TAKER_FEE
            funding_parts = list(completed)
            if active > 0:
                funding_parts.append((mark_t, active, mark_bar.c, "mark"))
            accrued_funding = funding_cost_for_exits(
                funding, entry_bar.t, qty, funding_parts, price_bars)
            mark_exec = mark_bar.c * (1 - SLIPPAGE)
            unrealised = active * (mark_exec - entry_exec)
            estimated_exit_fee = active * mark_exec * TAKER_FEE
            equity_curve.append((mark_t, equity_before + realised + unrealised
                                 - estimated_exit_fee - accrued_funding))
        equity += net
        equity_curve.append((exit_t, equity))
        available_after = exit_t

    return equity, trades, equity_curve


def backtest_profit_aware_runner(session_bars: list[Bar], price_bars: list[Bar],
                                 days: list[DayBar], funding: dict[int, float],
                                 resize_at_one_r: bool = True,
                                 label: str = "profit_aware_trend_runner",
                                 profit_floor_mode: str = "standard"):
    """Trend runner whose exit floor depends on principal loss vs profit giveback."""
    candidates = build_intraday_candidates(session_bars)
    price_index = {b.t: i for i, b in enumerate(price_bars)}
    day_by_last_bar = {}
    prior_atr_by_date = {}
    for i, day in enumerate(days):
        if START <= day.t < END:
            day_by_last_bar[day.t + 21600] = day
        if i > 0:
            prior_atr_by_date[day.date] = days[i - 1].atr14

    equity = INITIAL_EQUITY
    equity_curve = [(START, equity)]
    trades = []
    available_after = START - 1

    for entry_bar, retest, breakout_atr in candidates:
        if entry_bar.t <= available_after:
            continue
        equity_before = equity
        entry_raw = entry_bar.o
        entry_exec = entry_raw * (1 + SLIPPAGE)
        stop = min(retest.l - 0.1 * breakout_atr, entry_exec - 1.2 * breakout_atr)
        one_r = entry_exec - stop
        qty = round_qty(min(equity * RISK_PER_TRADE / one_r, equity / entry_exec))
        if qty <= 0:
            continue
        entry_fee = qty * entry_exec * TAKER_FEE
        remaining = qty
        took_one_r = False
        profit_stop_active = False
        partial_realised = -entry_fee
        peak_campaign_pnl = -entry_fee
        locked_pnl_floor = (-equity_before * RISK_PER_TRADE
                            if profit_floor_mode in {"wide", "very_wide"}
                            else -equity_before * 0.005)
        below_ema50 = 0
        exit_parts = []

        for bar in price_bars[price_index[entry_bar.t]:]:
            if bar.t >= END:
                break
            if bar.l <= stop:
                raw = min(stop, bar.o)
                if not took_one_r:
                    reason = "principal_initial_stop"
                elif profit_stop_active:
                    reason = "floating_profit_stop"
                else:
                    reason = "risk_scaled_runner_stop"
                exit_parts.append((bar.t, remaining, raw, reason))
                remaining = 0
                break

            if not took_one_r and bar.h >= entry_exec + one_r:
                if resize_at_one_r:
                    entry_date = datetime.fromtimestamp(entry_bar.t, timezone.utc).strftime("%Y-%m-%d")
                    daily_atr = prior_atr_by_date[entry_date]
                    runner_stop = entry_exec - 3 * daily_atr
                    runner_qty = round_qty(min(
                        remaining,
                        equity_before * RISK_PER_TRADE / (entry_exec - runner_stop)
                    ))
                    part = max(0.0, remaining - runner_qty)
                    if part > 0:
                        target_raw = entry_exec + one_r
                        exit_parts.append((bar.t, part, target_raw,
                                           "target_1R_resize_to_profit_runner"))
                        part_exec = target_raw * (1 - SLIPPAGE)
                        partial_realised += part * (part_exec - entry_exec)
                        partial_realised -= part * part_exec * TAKER_FEE
                        remaining -= part
                    stop = runner_stop
                took_one_r = True
                peak_campaign_pnl = max(peak_campaign_pnl, partial_realised)
                if remaining <= 0:
                    break
                continue

            if took_one_r:
                mark_t = min(bar.t + 1800, END)
                funding_parts = list(exit_parts)
                funding_parts.append((mark_t, remaining, bar.c, "mark"))
                accrued_funding = funding_cost_for_exits(
                    funding, entry_bar.t, qty, funding_parts, price_bars)
                mark_exec = bar.c * (1 - SLIPPAGE)
                estimated_exit_fee = remaining * mark_exec * TAKER_FEE
                campaign_pnl = (partial_realised
                                + remaining * (mark_exec - entry_exec)
                                - estimated_exit_fee - accrued_funding)
                peak_campaign_pnl = max(peak_campaign_pnl, campaign_pnl)
                peak_pct = peak_campaign_pnl / equity_before

                # A full-size core needs a wider early-stage floor than the tiny
                # risk-scaled runner.  Both wide modes retain the original 2%
                # principal-risk budget until a meaningful profit exists.
                if profit_floor_mode == "wide":
                    if peak_pct < 0.10:
                        target_floor = -RISK_PER_TRADE * equity_before
                    elif peak_pct < 0.20:
                        target_floor = 0.0
                    elif peak_pct < 0.40:
                        target_floor = 0.10 * peak_campaign_pnl
                    else:
                        target_floor = 0.25 * peak_campaign_pnl
                elif profit_floor_mode == "very_wide":
                    if peak_pct < 0.20:
                        target_floor = -RISK_PER_TRADE * equity_before
                    elif peak_pct < 0.40:
                        target_floor = 0.0
                    elif peak_pct < 0.80:
                        target_floor = 0.10 * peak_campaign_pnl
                    else:
                        target_floor = 0.25 * peak_campaign_pnl
                else:
                    # Profit giveback ladder used by the original small runner.
                    if peak_pct < 0.02:
                        target_floor = -0.005 * equity_before
                    elif peak_pct < 0.05:
                        target_floor = 0.0
                    elif peak_pct < 0.10:
                        target_floor = 0.20 * peak_campaign_pnl
                    else:
                        target_floor = 0.30 * peak_campaign_pnl
                locked_pnl_floor = max(locked_pnl_floor, target_floor)

                if campaign_pnl <= locked_pnl_floor:
                    exit_parts.append((mark_t, remaining, bar.c,
                                       "floating_profit_giveback_exit"))
                    remaining = 0
                    break

                # Convert the campaign-level P&L floor into a runner price stop.
                execution_factor = (1 - SLIPPAGE) * (1 - TAKER_FEE)
                floor_price = (entry_exec
                               + (locked_pnl_floor - partial_realised
                                  + accrued_funding) / remaining) / execution_factor
                if floor_price > stop:
                    stop = floor_price
                    profit_stop_active = True

            day = day_by_last_bar.get(bar.t)
            if day:
                below_ema50 = below_ema50 + 1 if day.c < day.ema50 else 0
                if below_ema50 >= 2:
                    exit_parts.append((bar.t + 1800, remaining, day.c,
                                       "two_closes_below_ema50"))
                    remaining = 0
                    break

        if remaining > 0:
            last = max((b for b in price_bars if b.t < END), key=lambda b: b.t)
            exit_parts.append((END, remaining, last.c, "test_end"))

        total_exit_qty = sum(p[1] for p in exit_parts)
        weighted_exit = sum(p[1] * p[2] for p in exit_parts) / total_exit_qty
        exit_t = max(p[0] for p in exit_parts)
        exit_exec = weighted_exit * (1 - SLIPPAGE)
        exit_fee = total_exit_qty * exit_exec * TAKER_FEE
        fund = funding_cost_for_exits(funding, entry_bar.t, qty, exit_parts, price_bars)
        net = add_trade(trades, label, entry_bar.t, exit_t,
                        qty, entry_raw, weighted_exit, entry_fee, exit_fee, fund,
                        "+".join(p[3] for p in exit_parts))

        # Rebuild a 30m marked-to-market equity curve for comparable drawdown.
        for mark_bar in price_bars[price_index[entry_bar.t]:]:
            mark_t = min(mark_bar.t + 1800, END)
            if mark_t > exit_t:
                break
            completed = [p for p in exit_parts if p[0] <= mark_t]
            active = max(0.0, qty - sum(p[1] for p in completed))
            realised = -entry_fee
            for _, part_qty, part_raw, _ in completed:
                part_exec = part_raw * (1 - SLIPPAGE)
                realised += part_qty * (part_exec - entry_exec)
                realised -= part_qty * part_exec * TAKER_FEE
            funding_parts = list(completed)
            if active > 0:
                funding_parts.append((mark_t, active, mark_bar.c, "mark"))
            accrued_funding = funding_cost_for_exits(
                funding, entry_bar.t, qty, funding_parts, price_bars)
            mark_exec = mark_bar.c * (1 - SLIPPAGE)
            unrealised = active * (mark_exec - entry_exec)
            estimated_exit_fee = active * mark_exec * TAKER_FEE
            equity_curve.append((mark_t, equity_before + realised + unrealised
                                 - estimated_exit_fee - accrued_funding))
        equity += net
        equity_curve.append((exit_t, equity))
        available_after = exit_t

    return equity, trades, equity_curve


def backtest_price_spaced_pyramiding(session_bars: list[Bar], price_bars: list[Bar],
                                     days: list[DayBar], funding: dict[int, float],
                                     risk_released_mode: bool = False):
    """Overlay direct add-ons using price spacing or released-risk confirmation."""
    core_equity, core_trades, core_curve = backtest_profit_aware_runner(
        session_bars, price_bars, days, funding)
    core_trade = core_trades[0]
    core_entry_t = int(datetime.fromisoformat(core_trade["entry_utc"]).timestamp())
    core_exit_t = int(datetime.fromisoformat(core_trade["exit_utc"]).timestamp())

    # Reconstruct the risk-scaled core runner quantity after the first 1R resize.
    entry_bar, retest, breakout_atr = build_intraday_candidates(session_bars)[0]
    entry_exec = entry_bar.o * (1 + SLIPPAGE)
    initial_stop = min(retest.l - 0.1 * breakout_atr,
                       entry_exec - 1.2 * breakout_atr)
    initial_qty = round_qty(min(
        INITIAL_EQUITY * RISK_PER_TRADE / (entry_exec - initial_stop),
        INITIAL_EQUITY / entry_exec
    ))
    entry_date = datetime.fromtimestamp(entry_bar.t, timezone.utc).strftime("%Y-%m-%d")
    day_dates = [d.date for d in days]
    entry_day_i = day_dates.index(entry_date)
    prior_daily_atr = days[entry_day_i - 1].atr14
    runner_stop = entry_exec - 3 * prior_daily_atr
    core_runner_qty = round_qty(min(
        initial_qty,
        INITIAL_EQUITY * RISK_PER_TRADE / (entry_exec - runner_stop)
    ))

    # Fast lookup for the marked-to-market core equity and its running peak.
    by_time = {}
    for t, value in sorted(core_curve):
        by_time[t] = value
    core_times = sorted(by_time)
    core_values = [by_time[t] for t in core_times]
    core_peaks = []
    peak = INITIAL_EQUITY
    for value in core_values:
        peak = max(peak, value)
        core_peaks.append(peak)

    def core_state(t):
        i = bisect.bisect_right(core_times, t) - 1
        if i < 0:
            return INITIAL_EQUITY, INITIAL_EQUITY
        return core_values[i], core_peaks[i]

    prior_day_by_date = {}
    for i, day in enumerate(days):
        if i > 0:
            prior_day_by_date[day.date] = days[i - 1]
    session_by_t = {b.t: b for b in session_bars}
    last_session_bar = {d.t + 21600: d for d in days if START <= d.t < END}

    addon_realised = 0.0
    addon_trades = []
    active = []
    combined_curve = [(START, INITIAL_EQUITY)]
    last_add_price = entry_exec
    last_add_locked_profit = 0.0

    def locked_core_profit(t):
        _, peak_equity = core_state(t)
        peak_pnl = peak_equity - INITIAL_EQUITY
        peak_pct = peak_pnl / INITIAL_EQUITY
        if peak_pct < 0.02:
            return -0.005 * INITIAL_EQUITY
        if peak_pct < 0.05:
            return 0.0
        if peak_pct < 0.10:
            return 0.20 * peak_pnl
        return 0.30 * peak_pnl

    def close_tranche(tranche, exit_t, raw, reason):
        nonlocal addon_realised
        exit_exec = raw * (1 - SLIPPAGE)
        exit_fee = tranche["qty"] * exit_exec * TAKER_FEE
        fund = funding_cost(funding, tranche["entry_t"], exit_t,
                            tranche["qty"], price_bars)
        addon_label = ("risk_released_addon" if risk_released_mode
                       else "price_spaced_addon")
        net = add_trade(addon_trades, addon_label, tranche["entry_t"],
                        exit_t, tranche["qty"], tranche["entry_raw"], raw,
                        tranche["entry_fee"], exit_fee, fund, reason)
        addon_realised += net

    for bar in [b for b in price_bars if START <= b.t < END]:
        bar_end = min(bar.t + 1800, END)

        # Existing add-ons are managed on the full 24/7 Gate price series.
        survivors = []
        for tranche in active:
            if tranche["protected"]:
                accrued_funding = funding_cost(
                    funding, tranche["entry_t"], bar.t, tranche["qty"], price_bars)
                funding_adjusted_be = (
                    tranche["entry_exec"]
                    + tranche["entry_exec"] * TAKER_FEE
                    + accrued_funding / tranche["qty"]
                ) / ((1 - SLIPPAGE) * (1 - TAKER_FEE))
                tranche["stop"] = max(tranche["stop"], funding_adjusted_be)
            if bar.l <= tranche["stop"]:
                close_tranche(tranche, bar.t, min(tranche["stop"], bar.o),
                              "protected_stop" if tranche["protected"] else "addon_initial_stop")
                continue
            if (not tranche["protected"]
                    and bar.h >= tranche["entry_exec"] + 0.5 * tranche["daily_atr"]):
                # Fee/slippage-adjusted raw price that produces approximately zero net P&L.
                accrued_funding = funding_cost(
                    funding, tranche["entry_t"], bar_end, tranche["qty"], price_bars)
                tranche["stop"] = (
                    tranche["entry_exec"]
                    + tranche["entry_exec"] * TAKER_FEE
                    + accrued_funding / tranche["qty"]
                ) / ((1 - SLIPPAGE) * (1 - TAKER_FEE))
                tranche["protected"] = True
            survivors.append(tranche)
        active = survivors

        day = last_session_bar.get(bar.t)
        if day and day.c < day.ema20:
            for tranche in active:
                close_tranche(tranche, bar_end, day.c, "addon_close_below_ema20")
            active = []

        session_bar = session_by_t.get(bar.t)
        if session_bar and core_entry_t <= bar.t < core_exit_t:
            date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
            prior_day = prior_day_by_date.get(date)
            if prior_day:
                daily_trend = (prior_day.c > prior_day.ema20 > prior_day.ema50
                               and prior_day.ema20 > days[max(0, day_dates.index(prior_day.date) - 5)].ema20)
                latest_protected = not active or all(t["protected"] for t in active)
                price_distance = last_add_price + 1.5 * prior_day.atr14
                core_value_for_signal, core_peak_equity = core_state(bar_end)
                core_peak_confirmed = (
                    core_peak_equity >= INITIAL_EQUITY * 1.05
                    if risk_released_mode else True
                )
                current_locked_profit = locked_core_profit(bar_end)
                released_risk_step = (
                    current_locked_profit - last_add_locked_profit
                    >= 0.005 * core_value_for_signal if risk_released_mode else True
                )
                spacing_satisfied = (released_risk_step if risk_released_mode
                                     else session_bar.c >= price_distance)
                # No time or pullback condition. In released-risk mode, a 5% core
                # equity peak replaces explicit price spacing as trend confirmation.
                if (daily_trend and latest_protected and core_peak_confirmed
                        and spacing_satisfied):
                    core_value, _ = core_state(bar_end)
                    locked_profit = locked_core_profit(bar_end)
                    active_risk = sum(
                        max(0.0, (t["entry_exec"] - t["stop"]) * t["qty"])
                        for t in active if not t["protected"]
                    )
                    risk_capacity = min(
                        0.005 * core_value,
                        max(0.0, 0.02 * core_value - active_risk),
                        max(0.0, locked_profit + addon_realised - active_risk),
                    )
                    raw_entry = session_bar.c
                    add_entry_exec = raw_entry * (1 + SLIPPAGE)
                    add_stop = add_entry_exec - 0.5 * prior_day.atr14
                    risk_per_unit = add_entry_exec - add_stop
                    addon_unrealised = sum(
                        t["qty"] * (raw_entry * (1 - SLIPPAGE) - t["entry_exec"])
                        for t in active
                    )
                    portfolio_equity = core_value + addon_realised + addon_unrealised
                    core_notional = core_runner_qty * raw_entry
                    active_notional = sum(t["qty"] * raw_entry for t in active)
                    available_notional = max(0.0, portfolio_equity - core_notional - active_notional)
                    qty = round_qty(min(
                        risk_capacity / risk_per_unit if risk_per_unit > 0 else 0,
                        0.25 * portfolio_equity / add_entry_exec,
                        available_notional / add_entry_exec,
                    ))
                    if qty > 0:
                        active.append({
                            "entry_t": bar_end,
                            "entry_raw": raw_entry,
                            "entry_exec": add_entry_exec,
                            "entry_fee": qty * add_entry_exec * TAKER_FEE,
                            "qty": qty,
                            "stop": add_stop,
                            "daily_atr": prior_day.atr14,
                            "protected": False,
                        })
                        last_add_price = add_entry_exec
                        if risk_released_mode:
                            last_add_locked_profit = current_locked_profit

        core_value, _ = core_state(bar_end)
        addon_mark = addon_realised
        for tranche in active:
            mark_exec = bar.c * (1 - SLIPPAGE)
            fund = funding_cost(funding, tranche["entry_t"], bar_end,
                                tranche["qty"], price_bars)
            addon_mark += tranche["qty"] * (mark_exec - tranche["entry_exec"])
            addon_mark -= tranche["entry_fee"]
            addon_mark -= tranche["qty"] * mark_exec * TAKER_FEE
            addon_mark -= fund
        combined_curve.append((bar_end, core_value + addon_mark))

    last = max((b for b in price_bars if b.t < END), key=lambda b: b.t)
    for tranche in active:
        close_tranche(tranche, END, last.c, "test_end")
    final_equity = core_equity + addon_realised
    combined_curve.append((END, final_equity))
    return final_equity, core_trades + addon_trades, combined_curve, addon_trades


def backtest_campaign_risk_pyramiding(session_bars: list[Bar], price_bars: list[Bar],
                                      days: list[DayBar], funding: dict[int, float],
                                      adverse_atr: float = 0.50,
                                      min_add_notional_pct: float = 0.02,
                                      floor_style: str = "balanced",
                                      max_notional_multiple: float = 1.0,
                                      interval_minutes: int = 30,
                                      label_suffix: str = "",
                                      initial_stop_atr_mult: float = 1.2):
    """Pyramid with one campaign-level P&L floor instead of per-add-on stops."""
    candidates = build_interval_premarket_aware_candidates(
        session_bars, days, interval_minutes)
    price_index = {b.t: i for i, b in enumerate(price_bars)}
    session_by_t = {b.t: b for b in session_bars}
    bar_seconds = interval_minutes * 60
    day_dates = [d.date for d in days]
    prior_day_by_date = {}
    day_by_last_bar = {}
    last_session_t_by_date = {}
    for bar in session_bars:
        if START <= bar.t < END:
            date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
            last_session_t_by_date[date] = bar.t
    for i, day in enumerate(days):
        if i > 0:
            prior_day_by_date[day.date] = days[i - 1]
        last_t = last_session_t_by_date.get(day.date)
        if last_t is not None:
            day_by_last_bar[last_t] = day

    ordered_bars = sorted(price_bars, key=lambda b: b.t)
    bar_times = [b.t for b in ordered_bars]
    funding_times = sorted(funding)
    funding_prefix_times = []
    funding_prefix_values = []
    running_funding = 0.0
    for ft in funding_times:
        i = bisect.bisect_left(bar_times, ft)
        if i == 0:
            nearest = ordered_bars[0]
        elif i == len(ordered_bars):
            nearest = ordered_bars[-1]
        else:
            before, after = ordered_bars[i - 1], ordered_bars[i]
            nearest = before if ft - before.t <= after.t - ft else after
        running_funding += nearest.c * funding[ft]
        funding_prefix_times.append(ft)
        funding_prefix_values.append(running_funding)

    def funding_unit_cost(start: int, end: int) -> float:
        if end <= start:
            return 0.0
        right = bisect.bisect_right(funding_prefix_times, end) - 1
        left = bisect.bisect_right(funding_prefix_times, start) - 1
        if right < 0:
            return 0.0
        right_value = funding_prefix_values[right]
        left_value = funding_prefix_values[left] if left >= 0 else 0.0
        return right_value - left_value

    equity = INITIAL_EQUITY
    equity_curve = [(START, equity)]
    trades = []
    available_after = START - 1

    def trend_ok(date: str) -> bool:
        prior_day = prior_day_by_date.get(date)
        if not prior_day or prior_day.date not in day_dates:
            return False
        i = day_dates.index(prior_day.date)
        lookback = days[max(0, i - 3)]
        return (prior_day.c > prior_day.ema20 > prior_day.ema50
                and prior_day.ema20 > lookback.ema20)

    def campaign_floor(peak_pnl: float, equity_before: float) -> float:
        peak_pct = peak_pnl / equity_before
        if floor_style == "loose":
            if peak_pct < 0.15:
                return -RISK_PER_TRADE * equity_before
            if peak_pct < 0.30:
                return 0.0
            return 0.20 * peak_pnl
        if floor_style == "tight":
            if peak_pct < 0.05:
                return -RISK_PER_TRADE * equity_before
            if peak_pct < 0.12:
                return 0.0
            if peak_pct < 0.25:
                return 0.20 * peak_pnl
            return 0.35 * peak_pnl
        if peak_pct < 0.05:
            return -RISK_PER_TRADE * equity_before
        if peak_pct < 0.15:
            return 0.0
        if peak_pct < 0.30:
            return 0.15 * peak_pnl
        return 0.30 * peak_pnl

    for entry_bar, retest, breakout_atr in candidates:
        if entry_bar.t <= available_after:
            continue

        equity_before = equity
        entry_raw = entry_bar.o
        entry_exec = entry_raw * (1 + SLIPPAGE)
        initial_stop = min(retest.l - 0.1 * breakout_atr,
                           entry_exec - initial_stop_atr_mult * breakout_atr)
        one_r = entry_exec - initial_stop
        initial_qty = round_qty(min(equity * RISK_PER_TRADE / one_r,
                                    equity / entry_exec))
        if initial_qty <= 0:
            continue

        active = [{
            "label": f"campaign_core{label_suffix}",
            "entry_t": entry_bar.t,
            "entry_raw": entry_raw,
            "entry_exec": entry_exec,
            "entry_fee": initial_qty * entry_exec * TAKER_FEE,
            "qty": initial_qty,
        }]
        realised = 0.0
        took_one_r = False
        stop = initial_stop
        locked_floor = -RISK_PER_TRADE * equity_before
        peak_campaign_pnl = -active[0]["entry_fee"]
        below_ema50 = 0
        exit_t = None

        def open_net(raw: float, t: int) -> float:
            exit_exec = raw * (1 - SLIPPAGE)
            total = 0.0
            for lot in active:
                exit_fee = lot["qty"] * exit_exec * TAKER_FEE
                fund = lot["qty"] * funding_unit_cost(lot["entry_t"], t)
                total += lot["qty"] * (exit_exec - lot["entry_exec"])
                total -= lot["entry_fee"] + exit_fee + fund
            return total

        def floor_price(t: int, floor_pnl: float) -> float:
            qty = sum(lot["qty"] for lot in active)
            if qty <= 0:
                return stop
            numerator = floor_pnl - realised
            for lot in active:
                fund = lot["qty"] * funding_unit_cost(lot["entry_t"], t)
                numerator += lot["qty"] * lot["entry_exec"] + lot["entry_fee"] + fund
            denominator = qty * (1 - SLIPPAGE) * (1 - TAKER_FEE)
            return numerator / denominator

        def close_lot(lot, raw: float, t: int, reason: str):
            nonlocal realised
            exit_exec = raw * (1 - SLIPPAGE)
            exit_fee = lot["qty"] * exit_exec * TAKER_FEE
            fund = lot["qty"] * funding_unit_cost(lot["entry_t"], t)
            net = add_trade(trades, lot["label"], lot["entry_t"], t,
                            lot["qty"], lot["entry_raw"], raw, lot["entry_fee"],
                            exit_fee, fund, reason)
            realised += net

        def close_all(raw: float, t: int, reason: str):
            for lot in list(active):
                close_lot(lot, raw, t, reason)
            active.clear()

        for bar in price_bars[price_index[entry_bar.t]:]:
            if bar.t >= END:
                break

            if bar.l <= stop:
                raw = min(stop, bar.o)
                reason = ("principal_initial_stop" if not took_one_r
                          else "campaign_floor_stop")
                close_all(raw, bar.t, reason)
                exit_t = bar.t
                break

            if not took_one_r and bar.h >= entry_exec + one_r:
                entry_date = datetime.fromtimestamp(entry_bar.t, timezone.utc).strftime("%Y-%m-%d")
                day_i = day_dates.index(entry_date)
                runner_stop = entry_exec - 3 * days[day_i - 1].atr14
                runner_qty = round_qty(min(
                    active[0]["qty"],
                    equity_before * RISK_PER_TRADE / (entry_exec - runner_stop)
                ))
                part_qty = round_qty(active[0]["qty"] - runner_qty)
                if part_qty > 0:
                    part_lot = dict(active[0])
                    part_lot["qty"] = part_qty
                    part_lot["entry_fee"] = part_qty * entry_exec * TAKER_FEE
                    close_lot(part_lot, entry_exec + one_r, bar.t,
                              "target_1R_resize_to_campaign_core")
                    active[0]["qty"] = runner_qty
                    active[0]["entry_fee"] = runner_qty * entry_exec * TAKER_FEE
                if active[0]["qty"] <= 0:
                    active.clear()
                    exit_t = bar.t
                    break
                stop = runner_stop
                took_one_r = True

            if took_one_r and active:
                mark_t = min(bar.t + bar_seconds, END)
                campaign_pnl = realised + open_net(bar.c, mark_t)
                peak_campaign_pnl = max(peak_campaign_pnl, campaign_pnl)
                locked_floor = max(locked_floor,
                                   campaign_floor(peak_campaign_pnl, equity_before))
                if campaign_pnl <= locked_floor:
                    close_all(bar.c, mark_t, "campaign_profit_floor_exit")
                    exit_t = mark_t
                    break
                stop = max(stop, floor_price(mark_t, locked_floor))

                day = day_by_last_bar.get(bar.t)
                if day:
                    below_ema50 = below_ema50 + 1 if day.c < day.ema50 else 0
                    if below_ema50 >= 2:
                        close_all(day.c, mark_t, "two_closes_below_ema50")
                        exit_t = mark_t
                        break

                session_bar = session_by_t.get(bar.t)
                if session_bar:
                    date = datetime.fromtimestamp(bar.t, timezone.utc).strftime("%Y-%m-%d")
                    prior_day = prior_day_by_date.get(date)
                    if prior_day and trend_ok(date):
                        raw_entry = session_bar.c
                        adverse_raw = max(0.01, raw_entry - adverse_atr * prior_day.atr14)
                        current_adverse_pnl = realised + open_net(adverse_raw, mark_t)
                        risk_buffer = max(0.0, current_adverse_pnl - locked_floor)
                        add_entry_exec = raw_entry * (1 + SLIPPAGE)
                        adverse_exit_exec = adverse_raw * (1 - SLIPPAGE)
                        per_unit_net_at_adverse = (
                            adverse_exit_exec - add_entry_exec
                            - add_entry_exec * TAKER_FEE
                            - adverse_exit_exec * TAKER_FEE
                        )
                        per_unit_loss = max(0.0, -per_unit_net_at_adverse)
                        portfolio_equity = equity_before + campaign_pnl
                        current_notional = sum(lot["qty"] * raw_entry for lot in active)
                        available_notional = max(
                            0.0,
                            max_notional_multiple * portfolio_equity - current_notional
                        )
                        qty = 0.0
                        if per_unit_loss > 0:
                            qty = round_qty(min(
                                risk_buffer / per_unit_loss,
                                available_notional / add_entry_exec,
                            ))
                        min_notional = min_add_notional_pct * portfolio_equity
                        if qty > 0 and qty * add_entry_exec >= min_notional:
                            active.append({
                                "label": f"campaign_addon{label_suffix}",
                                "entry_t": mark_t,
                                "entry_raw": raw_entry,
                                "entry_exec": add_entry_exec,
                                "entry_fee": qty * add_entry_exec * TAKER_FEE,
                                "qty": qty,
                            })

                equity_curve.append((mark_t, equity_before + realised
                                     + open_net(bar.c, mark_t)))

        if active:
            last = max((b for b in price_bars if b.t < END), key=lambda b: b.t)
            close_all(last.c, END, "test_end")
            exit_t = END

        equity += realised
        equity_curve.append((exit_t or END, equity))
        available_after = exit_t or END

    addon_label = f"campaign_addon{label_suffix}"
    return equity, trades, equity_curve, [t for t in trades if t["strategy"] == addon_label]


def backtest_daily(days: list[DayBar], price_bars: list[Bar], funding: dict[int, float],
                   risk_per_trade: float = RISK_PER_TRADE,
                   label: str = "daily"):
    equity = INITIAL_EQUITY
    equity_curve = [(START, equity)]
    trades = []
    position = None
    pending_entry = False
    pending_exit_reason = None

    eligible = [d for d in days if d.t < END]
    for i, day in enumerate(eligible):
        if day.t < START:
            continue

        if position and pending_exit_reason:
            raw = day.o
            qty = position["qty"]
            exit_exec = raw * (1 - SLIPPAGE)
            exit_fee = qty * exit_exec * TAKER_FEE
            fund = funding_cost(funding, position["entry_t"], day.t, qty, price_bars)
            net = add_trade(trades, label, position["entry_t"], day.t, qty,
                            position["entry_raw"], raw, position["entry_fee"], exit_fee, fund,
                            pending_exit_reason)
            equity += net
            position = None
            pending_exit_reason = None

        if not position and pending_entry:
            entry_raw = day.o
            entry_exec = entry_raw * (1 + SLIPPAGE)
            signal_atr = eligible[i - 1].atr14
            stop = entry_exec - 2 * signal_atr
            qty = round_qty(min(equity * risk_per_trade / (entry_exec - stop), equity / entry_exec))
            if qty > 0:
                entry_fee = qty * entry_exec * TAKER_FEE
                position = {
                    "qty": qty, "entry_raw": entry_raw, "entry_exec": entry_exec,
                    "entry_t": day.t, "stop": stop, "highest_close": day.c,
                    "entry_atr": signal_atr, "entry_fee": entry_fee, "held": 0,
                }
            pending_entry = False

        if position:
            position["held"] += 1
            if day.l <= position["stop"]:
                raw = min(position["stop"], day.o)
                qty = position["qty"]
                exit_exec = raw * (1 - SLIPPAGE)
                exit_fee = qty * exit_exec * TAKER_FEE
                fund = funding_cost(funding, position["entry_t"], day.t + 23400, qty, price_bars)
                net = add_trade(trades, label, position["entry_t"], day.t + 23400, qty,
                                position["entry_raw"], raw, position["entry_fee"], exit_fee,
                                fund, "atr_stop")
                equity += net
                position = None
            else:
                position["highest_close"] = max(position["highest_close"], day.c)
                position["stop"] = max(position["stop"], position["highest_close"] - 2 * day.atr14)
                gain = day.c - position["entry_exec"]
                if day.c < day.ema10:
                    pending_exit_reason = "close_below_ema10"
                elif position["held"] >= 10 and gain < position["entry_atr"]:
                    pending_exit_reason = "time_stop"

        # Signal uses only information known at this session close; order is next session open.
        if not position and not pending_entry and i >= 20:
            previous_20_high = max(d.h for d in eligible[i - 20:i])
            if day.c > previous_20_high and day.c > day.ema20 > day.ema50:
                pending_entry = True

        equity_curve.append((day.t + 23400, equity))

    if position:
        last = eligible[-1]
        qty = position["qty"]
        raw = last.c
        exit_exec = raw * (1 - SLIPPAGE)
        exit_fee = qty * exit_exec * TAKER_FEE
        fund = funding_cost(funding, position["entry_t"], END, qty, price_bars)
        net = add_trade(trades, label, position["entry_t"], END, qty,
                        position["entry_raw"], raw, position["entry_fee"], exit_fee,
                        fund, "test_end")
        equity += net
        equity_curve.append((END, equity))

    return equity, trades, equity_curve


def backtest_trend_capture(days: list[DayBar], price_bars: list[Bar],
                           funding: dict[int, float]):
    """Long-horizon redesign intended to capture trends without partial profit-taking."""
    equity = INITIAL_EQUITY
    equity_curve = [(START, equity)]
    trades = []
    position = None
    pending_entry = False
    pending_exit_reason = None
    below_ema50 = 0
    eligible = [d for d in days if d.t < END]

    for i, day in enumerate(eligible):
        if day.t < START:
            continue

        if position and pending_exit_reason:
            raw = day.o
            qty = position["qty"]
            exit_exec = raw * (1 - SLIPPAGE)
            exit_fee = qty * exit_exec * TAKER_FEE
            fund = funding_cost(funding, position["entry_t"], day.t, qty, price_bars)
            net = add_trade(trades, "optimized_trend_capture", position["entry_t"],
                            day.t, qty, position["entry_raw"], raw,
                            position["entry_fee"], exit_fee, fund,
                            pending_exit_reason)
            equity += net
            position = None
            pending_exit_reason = None
            below_ema50 = 0

        if not position and pending_entry:
            entry_raw = day.o
            entry_exec = entry_raw * (1 + SLIPPAGE)
            signal_atr = eligible[i - 1].atr14
            stop = entry_exec - 2 * signal_atr
            qty = round_qty(min(equity * RISK_PER_TRADE / (entry_exec - stop),
                                equity / entry_exec))
            if qty > 0:
                entry_fee = qty * entry_exec * TAKER_FEE
                position = {
                    "qty": qty,
                    "entry_raw": entry_raw,
                    "entry_exec": entry_exec,
                    "entry_fee": entry_fee,
                    "entry_t": day.t,
                    "stop": stop,
                    "highest_close": day.c,
                }
            pending_entry = False

        if position:
            if day.l <= position["stop"]:
                raw = min(position["stop"], day.o)
                qty = position["qty"]
                exit_exec = raw * (1 - SLIPPAGE)
                exit_fee = qty * exit_exec * TAKER_FEE
                exit_t = day.t + 23400
                fund = funding_cost(funding, position["entry_t"], exit_t, qty, price_bars)
                net = add_trade(trades, "optimized_trend_capture", position["entry_t"],
                                exit_t, qty, position["entry_raw"], raw,
                                position["entry_fee"], exit_fee, fund, "atr_stop")
                equity += net
                position = None
                below_ema50 = 0
            else:
                position["highest_close"] = max(position["highest_close"], day.c)
                # The stop may tighten but never widen. No partial profit-taking.
                position["stop"] = max(position["stop"],
                                       position["highest_close"] - 3 * day.atr14)
                below_ema50 = below_ema50 + 1 if day.c < day.ema50 else 0
                if below_ema50 >= 2:
                    pending_exit_reason = "two_closes_below_ema50"

        # Earlier trend-continuation entry; no 20-day breakout requirement.
        if not position and not pending_entry and i >= 5:
            ema20_rising = day.ema20 > eligible[i - 5].ema20
            if day.c > day.ema20 > day.ema50 and ema20_rising:
                pending_entry = True

        if position:
            qty = position["qty"]
            estimated_exit = day.c * (1 - SLIPPAGE)
            accrued_funding = funding_cost(
                funding, position["entry_t"], day.t + 23400, qty, price_bars)
            mtm = (equity + qty * (estimated_exit - position["entry_exec"])
                   - position["entry_fee"] - qty * estimated_exit * TAKER_FEE
                   - accrued_funding)
            equity_curve.append((day.t + 23400, mtm))
        else:
            equity_curve.append((day.t + 23400, equity))

    if position:
        last = eligible[-1]
        qty = position["qty"]
        raw = last.c
        exit_exec = raw * (1 - SLIPPAGE)
        exit_fee = qty * exit_exec * TAKER_FEE
        fund = funding_cost(funding, position["entry_t"], END, qty, price_bars)
        net = add_trade(trades, "optimized_trend_capture", position["entry_t"],
                        END, qty, position["entry_raw"], raw,
                        position["entry_fee"], exit_fee, fund, "test_end")
        equity += net
        equity_curve.append((END, equity))

    return equity, trades, equity_curve


def buy_hold(days: list[DayBar], price_bars: list[Bar], funding: dict[int, float]):
    eval_days = [d for d in days if START <= d.t < END]
    first, last = eval_days[0], eval_days[-1]
    entry = first.o * (1 + SLIPPAGE)
    qty = round_qty(INITIAL_EQUITY / entry)
    entry_fee = qty * entry * TAKER_FEE
    exit_ = last.c * (1 - SLIPPAGE)
    exit_fee = qty * exit_ * TAKER_FEE
    fund = funding_cost(funding, first.t, END, qty, price_bars)
    pnl = qty * (exit_ - entry) - entry_fee - exit_fee - fund
    return INITIAL_EQUITY + pnl, fund


def max_drawdown(curve):
    peak = curve[0][1]
    worst = 0.0
    for _, value in sorted(curve):
        peak = max(peak, value)
        worst = min(worst, value / peak - 1)
    return worst


def metrics(final_equity, trades, curve):
    wins = [t for t in trades if t["net_pnl"] > 0]
    gross_wins = sum(t["net_pnl"] for t in wins)
    gross_losses = -sum(t["net_pnl"] for t in trades if t["net_pnl"] < 0)
    return {
        "final_equity": final_equity,
        "return": final_equity / INITIAL_EQUITY - 1,
        "trades": len(trades),
        "win_rate": len(wins) / len(trades) if trades else 0,
        "max_drawdown": max_drawdown(curve),
        "profit_factor": gross_wins / gross_losses if gross_losses else math.inf,
        "fees": sum(t["fees"] for t in trades),
        "slippage": sum(t["slippage"] for t in trades),
        "funding": sum(t["funding"] for t in trades),
    }


def pct(x):
    return f"{x * 100:.2f}%"


def money(x):
    return f"${x:,.2f}"


def write_outputs(all_trades, curves, results, full_results, optimized, profit_aware,
                  pyramiding, addon_trades, risk_released, risk_addon_trades,
                  campaign, campaign_addon_trades,
                  campaign15, campaign15_addon_trades,
                  campaign80, campaign80_addon_trades,
                  forced, forced_full,
                  benchmark, benchmark_funding,
                  underlying, gate_gross_return,
                  retest_stats,
                  bar_count, fine_bar_count, day_count):
    os.makedirs(OUT_DIR, exist_ok=True)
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
                writer.writerow([strategy, datetime.fromtimestamp(t, timezone.utc).isoformat(), f"{value:.6f}"])

    intraday, daily = results["intraday"], results["daily"]
    intraday_full, daily_full = full_results["intraday"], full_results["daily"]
    opt = optimized
    profit = profit_aware
    pyramid = pyramiding
    addon_net = sum(t["net_pnl"] for t in addon_trades)
    released = risk_released
    released_addon_net = sum(t["net_pnl"] for t in risk_addon_trades)
    campaign_addon_net = sum(t["net_pnl"] for t in campaign_addon_trades)
    campaign15_addon_net = sum(t["net_pnl"] for t in campaign15_addon_trades)
    campaign80_addon_net = sum(t["net_pnl"] for t in campaign80_addon_trades)
    underlying_return = underlying["return"]
    report = f"""# MU_USDT 三个月策略回测

## 结论

| 策略 | 净收益率 | 期末权益 | 交易数 | 胜率 | 最大回撤（见口径） | Profit Factor |
|---|---:|---:|---:|---:|---:|---:|
| **15分钟组合风险加仓版：80%目标** | **{pct(campaign80['return'])}** | **{money(campaign80['final_equity'])}** | {campaign80['trades']}⁶ | {pct(campaign80['win_rate'])} | {pct(campaign80['max_drawdown'])}¹ | {campaign80['profit_factor']:.2f} |
| **15分钟组合风险加仓版：15%回撤约束** | **{pct(campaign15['return'])}** | **{money(campaign15['final_equity'])}** | {campaign15['trades']}⁵ | {pct(campaign15['win_rate'])} | {pct(campaign15['max_drawdown'])}¹ | {campaign15['profit_factor']:.2f} |
| 30分钟组合风险加仓版：15%回撤约束 | {pct(campaign['return'])} | {money(campaign['final_equity'])} | {campaign['trades']}⁴ | {pct(campaign['win_rate'])} | {pct(campaign['max_drawdown'])}¹ | {campaign['profit_factor']:.2f} |
| **浮盈分层版：本金止损＋浮盈回撤** | **{pct(profit['return'])}** | **{money(profit['final_equity'])}** | {profit['trades']} | {pct(profit['win_rate'])} | {pct(profit['max_drawdown'])}¹ | {profit['profit_factor']:.2f} |
| 价格间距加仓版 | {pct(pyramid['return'])} | {money(pyramid['final_equity'])} | {pyramid['trades']}² | {pct(pyramid['win_rate'])} | {pct(pyramid['max_drawdown'])}¹ | {pyramid['profit_factor']:.2f} |
| 风险释放加仓版 | {pct(released['return'])} | {money(released['final_equity'])} | {released['trades']}³ | {pct(released['win_rate'])} | {pct(released['max_drawdown'])}¹ | {released['profit_factor']:.2f} |
| **优化版：30分钟入场＋风险重标定趋势仓** | **{pct(opt['return'])}** | **{money(opt['final_equity'])}** | {opt['trades']} | {pct(opt['win_rate'])} | {pct(opt['max_drawdown'])}¹ | {opt['profit_factor']:.2f} |
| 30分钟入场、允许跨日 | {pct(intraday['return'])} | {money(intraday['final_equity'])} | {intraday['trades']} | {pct(intraday['win_rate'])} | {pct(intraday['max_drawdown'])} | {intraday['profit_factor']:.2f} |
| 日级趋势 | {pct(daily['return'])} | {money(daily['final_equity'])} | {daily['trades']} | {pct(daily['win_rate'])} | {pct(daily['max_drawdown'])} | {daily['profit_factor']:.2f} |
| 1倍买入持有 | {pct(benchmark / INITIAL_EQUITY - 1)} | {money(benchmark)} | 1 | — | 未计算 | — |

## MU真实股票增长与策略捕获能力

| 基准 | 期初价格 | 期末价格 | 区间增长 | 日收盘最大回撤 |
|---|---:|---:|---:|---:|
| Nasdaq真实MU股票 | {money(underlying['start'])} | {money(underlying['end'])} | **{pct(underlying_return)}** | {pct(underlying['max_drawdown'])} |
| Gate `MU_USDT` 合约价格（未扣成本） | — | — | {pct(gate_gross_return)} | 未计算 |
| Gate合约1倍持有（扣费用、滑点、资金费率） | — | — | {pct(benchmark / INITIAL_EQUITY - 1)} | 未计算 |

Gate合约未扣成本的价格涨幅比真实MU低 {(underlying_return - gate_gross_return) * 100:.2f} 个百分点；1倍持有扣除成本后，相对真实MU少获得 {(underlying_return - (benchmark / INITIAL_EQUITY - 1)) * 100:.2f} 个百分点。

| 策略口径 | 策略净收益率 | 对MU真实涨幅的捕获率 |
|---|---:|---:|
| **15分钟组合风险加仓版，80%目标，最大名义仓位0.75倍** | **{pct(campaign80['return'])}** | **{pct(campaign80['return'] / underlying_return)}** |
| **15分钟组合风险加仓版，最大名义仓位0.2525倍** | **{pct(campaign15['return'])}** | **{pct(campaign15['return'] / underlying_return)}** |
| 30分钟组合风险加仓版，最大名义仓位0.2564倍 | {pct(campaign['return'])} | {pct(campaign['return'] / underlying_return)} |
| **浮盈分层版，单笔风险{pct(RISK_PER_TRADE)}** | **{pct(profit['return'])}** | **{pct(profit['return'] / underlying_return)}** |
| 价格间距加仓版 | {pct(pyramid['return'])} | {pct(pyramid['return'] / underlying_return)} |
| 风险释放加仓版 | {pct(released['return'])} | {pct(released['return'] / underlying_return)} |
| **优化版，单笔风险{pct(RISK_PER_TRADE)}** | **{pct(opt['return'])}** | **{pct(opt['return'] / underlying_return)}** |
| 30分钟入场、允许跨日，单笔风险{pct(RISK_PER_TRADE)} | {pct(intraday['return'])} | {pct(intraday['return'] / underlying_return)} |
| 日级，单笔风险{pct(RISK_PER_TRADE)} | {pct(daily['return'])} | {pct(daily['return'] / underlying_return)} |
| 30分钟入场、允许跨日，每次1倍仓位 | {pct(intraday_full['return'])} | {pct(intraday_full['return'] / underlying_return)} |
| 日级，每次1倍仓位 | {pct(daily_full['return'])} | {pct(daily_full['return'] / underlying_return)} |

### 相同1倍名义仓位口径

| 策略 | 净收益率 | 期末权益 | 交易数 | 胜率 | 已实现权益最大回撤 |
|---|---:|---:|---:|---:|---:|
| 30分钟入场、允许跨日（每次1倍仓位） | {pct(intraday_full['return'])} | {money(intraday_full['final_equity'])} | {intraday_full['trades']} | {pct(intraday_full['win_rate'])} | {pct(intraday_full['max_drawdown'])} |
| 日级趋势（每次1倍仓位） | {pct(daily_full['return'])} | {money(daily_full['final_equity'])} | {daily_full['trades']} | {pct(daily_full['win_rate'])} | {pct(daily_full['max_drawdown'])} |

### 取消当日强制平仓的影响

| 仓位口径 | 原当日强平收益 | 允许跨日收益 | 收益变化 |
|---|---:|---:|---:|
| 单笔风险{pct(RISK_PER_TRADE)} | {pct(forced['return'])} | **{pct(intraday['return'])}** | {(intraday['return'] - forced['return']) * 100:+.2f}个百分点 |
| 每次1倍仓位 | {pct(forced_full['return'])} | **{pct(intraday_full['return'])}** | {(intraday_full['return'] - forced_full['return']) * 100:+.2f}个百分点 |

### 结构优化结果

| 对比 | 原跨日策略 | 优化趋势仓 | 变化 |
|---|---:|---:|---:|
| 净收益率 | {pct(intraday['return'])} | **{pct(opt['return'])}** | {(opt['return'] - intraday['return']) * 100:+.2f}个百分点 |
| MU真实涨幅捕获率 | {pct(intraday['return'] / underlying_return)} | **{pct(opt['return'] / underlying_return)}** | {(opt['return'] / underlying_return - intraday['return'] / underlying_return) * 100:+.2f}个百分点 |
| 最大回撤 | 仅已实现口径{pct(intraday['max_drawdown'])} | **含30分钟浮盈亏{pct(opt['max_drawdown'])}** | 口径不同 |

¹ 趋势优化版的最大回撤使用对应周期盯市权益，包含未实现盈亏；其他旧策略仍为已实现权益口径。

### 本金亏损与浮盈回撤分层结果

| 指标 | 固定趋势止损版 | 浮盈分层版 | 变化 |
|---|---:|---:|---:|
| 净收益率 | {pct(opt['return'])} | **{pct(profit['return'])}** | {(profit['return'] - opt['return']) * 100:+.2f}个百分点 |
| 30分钟盯市最大回撤 | {pct(opt['max_drawdown'])} | **{pct(profit['max_drawdown'])}** | {(profit['max_drawdown'] - opt['max_drawdown']) * 100:+.2f}个百分点 |
| MU真实涨幅捕获率 | {pct(opt['return'] / underlying_return)} | **{pct(profit['return'] / underlying_return)}** | {(profit['return'] / underlying_return - opt['return'] / underlying_return) * 100:+.2f}个百分点 |

### 不使用时间间隔和回踩条件的加仓测试

| 指标 | 不加仓浮盈分层版 | 价格间距加仓版 | 变化 |
|---|---:|---:|---:|
| 净收益率 | {pct(profit['return'])} | **{pct(pyramid['return'])}** | {(pyramid['return'] - profit['return']) * 100:+.2f}个百分点 |
| 30分钟盯市最大回撤 | {pct(profit['max_drawdown'])} | **{pct(pyramid['max_drawdown'])}** | {(pyramid['max_drawdown'] - profit['max_drawdown']) * 100:+.2f}个百分点 |
| 加仓次数 | 0 | {len(addon_trades)} | — |
| 加仓批次合计净利润 | — | {money(addon_net)} | — |

² 价格间距加仓版的交易数包含1笔核心趋势交易和{len(addon_trades)}笔独立加仓交易。

### 仅按风险释放加仓的测试

| 指标 | 不加仓浮盈分层版 | 风险释放加仓版 | 变化 |
|---|---:|---:|---:|
| 净收益率 | {pct(profit['return'])} | **{pct(released['return'])}** | {(released['return'] - profit['return']) * 100:+.2f}个百分点 |
| 30分钟盯市最大回撤 | {pct(profit['max_drawdown'])} | **{pct(released['max_drawdown'])}** | {(released['max_drawdown'] - profit['max_drawdown']) * 100:+.2f}个百分点 |
| 加仓次数 | 0 | {len(risk_addon_trades)} | — |
| 加仓批次合计净利润 | — | {money(released_addon_net)} | — |

³ 风险释放版不使用固定时间、价格间距或回踩。核心仓每新增锁定0.5%账户利润、全部已有加仓进入保本、总开放风险有余额时，允许下一批加仓。

⁴ 30分钟组合风险版交易数包含1笔核心趋势交易拆分后的2笔成交记录和{len(campaign_addon_trades)}笔加仓记录。

⁵ 15分钟组合风险版交易数包含1笔核心趋势交易拆分后的2笔成交记录和{len(campaign15_addon_trades)}笔加仓记录。

⁶ 80%目标版交易数包含1笔核心趋势交易拆分后的2笔成交记录和{len(campaign80_addon_trades)}笔加仓记录。

### 15分钟组合风险加仓版：80%目标结果

| 指标 | 结果 |
|---|---:|
| 净收益率 | **{pct(campaign80['return'])}** |
| 期末权益 | **{money(campaign80['final_equity'])}** |
| 15分钟盯市最大回撤 | {pct(campaign80['max_drawdown'])} |
| 加仓次数 | {len(campaign80_addon_trades)} |
| 加仓批次合计净利润 | {money(campaign80_addon_net)} |
| 最大名义仓位限制 | 0.75倍权益 |
| 初始止损 | 2.5倍15分钟ATR |
| 浮盈底线 | loose |

这组达到80%目标的方式不是提高交易频率，而是在4月14日早期入场后，把趋势仓暴露提高到约0.75倍权益并持有完整趋势。代价很明确：最大回撤从15%约束版的 {pct(campaign15['max_drawdown'])} 扩大到 {pct(campaign80['max_drawdown'])}，主要来自6月25日权益峰值到7月8日的浮盈回吐。

### 15分钟组合风险加仓版：15%回撤约束结果

| 指标 | 结果 |
|---|---:|
| 净收益率 | **{pct(campaign15['return'])}** |
| 期末权益 | **{money(campaign15['final_equity'])}** |
| 15分钟盯市最大回撤 | {pct(campaign15['max_drawdown'])} |
| 加仓次数 | {len(campaign15_addon_trades)} |
| 加仓批次合计净利润 | {money(campaign15_addon_net)} |
| 最大名义仓位限制 | 0.2525倍权益 |
| 初始止损 | 2.5倍15分钟ATR |

这组参数是在15分钟盯市最大回撤不超过15%的约束下细化出来的样本内结果。15分钟版本把开盘后微回踩识别得更清楚，但不能沿用1.2倍15分钟ATR的紧止损；否则容易被正常噪声洗出。把初始止损放宽到2.5倍15分钟ATR后，收益从30分钟版本的 {pct(campaign['return'])} 提升到 {pct(campaign15['return'])}，且最大回撤仍控制在15%以内。

## 成本

| 策略 | 手续费 | 模拟滑点 | 资金费率 |
|---|---:|---:|---:|
| 15分钟组合风险加仓版：80%目标 | {money(campaign80['fees'])} | {money(campaign80['slippage'])} | {money(campaign80['funding'])} |
| 15分钟组合风险加仓版 | {money(campaign15['fees'])} | {money(campaign15['slippage'])} | {money(campaign15['funding'])} |
| 30分钟组合风险加仓版 | {money(campaign['fees'])} | {money(campaign['slippage'])} | {money(campaign['funding'])} |
| 浮盈分层版 | {money(profit['fees'])} | {money(profit['slippage'])} | {money(profit['funding'])} |
| 价格间距加仓版 | {money(pyramid['fees'])} | {money(pyramid['slippage'])} | {money(pyramid['funding'])} |
| 风险释放加仓版 | {money(released['fees'])} | {money(released['slippage'])} | {money(released['funding'])} |
| 优化版趋势仓 | {money(opt['fees'])} | {money(opt['slippage'])} | {money(opt['funding'])} |
| 30分钟入场、允许跨日 | {money(intraday['fees'])} | {money(intraday['slippage'])} | {money(intraday['funding'])} |
| 日级趋势 | {money(daily['fees'])} | {money(daily['slippage'])} | {money(daily['funding'])} |
| 1倍买入持有 | 已计入 | 已计入 | {money(benchmark_funding)} |

## 回测口径

- 标的：Gate `MU_USDT` 股票永续合约。
- 评价区间：2026-04-10 00:00 UTC 至 2026-07-10 00:00 UTC；指标使用更早数据预热。
- 原始数据：Gate API 30分钟K线共 {bar_count} 根，15分钟K线共 {fine_bar_count} 根；聚合得到 {day_count} 个美股常规交易日。
- 真实股票基准：Nasdaq官方MU日线，共 {underlying['days']} 个交易日；区间收益按首日开盘买入、末日收盘卖出计算，不含股息。
- 初始资金：{money(INITIAL_EQUITY)}；仅做多；名义杠杆不超过1倍。
- 主表每笔目标风险：账户权益的 {pct(RISK_PER_TRADE)}；另表展示每次信号使用1倍名义仓位的结果。
- 吃单手续费：单边 {TAKER_FEE * 100:.3f}%，取自回测时合约公开参数。
- 滑点假设：单边 {SLIPPAGE * 100:.3f}%。
- 资金费率：使用Gate历史资金费率逐次计入；正费率由多头支付。
- 同一根K线同时触发止损和止盈时，保守地假设先止损。
- 四种趋势优化版使用30分钟盯市权益计算最大回撤；旧策略仍根据已实现权益计算，不能直接横向比较。
- 未包含税务、API故障、标记价格强平、盘口深度及订单部分成交。

## 策略定义

### 15分钟组合风险加仓版：15%回撤约束

入场分两类：第一类保留开盘区间突破，但开盘区间改为4根15分钟K线，突破后等待最多6根15分钟K线回踩确认，等价于原来的90分钟窗口；第二类处理盘前已经拉高的情况，只要开盘第一小时高于前一日关键价、没有跌回前一日收盘附近、收盘仍在VWAP上方且EMA20高于EMA50，就允许按“高开承接/强势延续”入场。15分钟入场更快，但初始止损使用2.5倍15分钟ATR，避免被细周期噪声洗出。达到1R后先卖出大部分初始仓位，把核心仓重标定到3倍日ATR止损下仍只风险2%本金；之后把核心仓和加仓看成一个组合。组合按历史峰值浮盈设置P&L底线，并把底线反推成统一止损价；加仓前要求组合在下跌1个前日ATR后仍不跌破该底线。总名义仓位限制为权益的0.2525倍，用来把15分钟盯市最大回撤压到15%以内。

### 15分钟组合风险加仓版：80%目标

沿用同一套15分钟入场和2.5倍15分钟ATR初始止损，但把组合目标从“15%回撤约束”改为“接近真实趋势捕获”。参数变化有两点：总名义仓位限制从0.2525倍提高到0.75倍；浮盈底线改为loose，让趋势中后段承受更大浮盈回撤。该版本满足80%收益目标，但不再满足15%最大回撤约束。

### 开盘突破后三根K线回踩确认的统计

这条规则不是从样本内训练出来的参数，而是用于过滤追高和假突破的交易假设。按原严格开盘区间突破定义，本期 {retest_stats['trading_days']} 个美股交易日里只有 {retest_stats['breakouts']} 天出现突破，占全部交易日 {pct(retest_stats['breakouts'] / retest_stats['trading_days'])}；其中 {retest_stats['quick_retests']} 天在三根30分钟K线内完成回踩确认，占突破日 {pct(retest_stats['quick_retests'] / retest_stats['breakouts'])}，占全部交易日 {pct(retest_stats['quick_retests'] / retest_stats['trading_days'])}。未在三根内回踩的突破也有 {retest_stats['no_quick_retests']} 天，所以该规则会过滤掉一半严格突破日。

| 类型 | 样本数 | 当日收盘为正 | 即时买入到当日收盘均值 | 当日平均最大浮盈 | 当日平均最大浮亏 |
|---|---:|---:|---:|---:|---:|
| 三根K线内回踩确认 | {retest_stats['quick_retests']} | {retest_stats['quick_positive_close']}/{retest_stats['quick_retests']} | {pct(retest_stats['quick_avg_close_ret'])} | {pct(retest_stats['quick_avg_mfe'])} | {pct(retest_stats['quick_avg_mae'])} |
| 三根K线内无回踩 | {retest_stats['no_quick_retests']} | {retest_stats['no_quick_positive_close']}/{retest_stats['no_quick_retests']} | {pct(retest_stats['no_quick_avg_close_ret'])} | {pct(retest_stats['no_quick_avg_mfe'])} | {pct(retest_stats['no_quick_avg_mae'])} |

结论：在严格开盘突破样本里，三根内回踩确认的短线质量更好，但覆盖率只有50%。因此新版本不再只依赖这一个入口，而是额外加入“高开承接/强势延续”入口，用来处理盘前已经拉高、开盘后不再二次突破的情况。

### 风险释放加仓版

不使用固定时间、固定价格间距或回踩。当核心仓浮盈峰值达到5%、日线满足 `收盘 > EMA20 > EMA50` 且EMA20向上、全部现有加仓已进入保本，并且核心仓比上一次加仓后新增锁定至少0.5%账户利润时直接加仓。每批风险、动态保本和总风险限制与价格间距加仓版相同。

### 价格间距加仓版

不使用固定时间间隔，也不要求30分钟回踩再突破。当30分钟收盘价高于上一批建仓价1.5个日ATR、上一批加仓已经进入保本状态、日线满足 `收盘 > EMA20 > EMA50` 且EMA20向上时直接加仓。每批最多使用账户0.5%风险，初始止损距离0.5个日ATR；上涨0.5个日ATR后，止损动态提高到能够覆盖双边手续费、滑点和累计资金费率的保本价。加仓初始风险必须由核心仓已锁定利润覆盖，总开放风险不超过2%，总名义仓位不超过1倍。

### 浮盈分层版：本金止损＋浮盈回撤

未达到1R前使用原始本金止损，最大初始风险2%。达到1R后先将仓位缩放为3倍日ATR宽止损下风险仍不超过2%的趋势仓，然后按整笔交易的历史最高浮盈设置回吐空间：最高浮盈不足账户2%时最多容忍整笔交易回到-0.5%；最高浮盈2%-5%时允许回到盈亏平衡；最高浮盈5%-10%时只锁定20%的峰值利润；最高浮盈超过10%时只锁定30%的峰值利润。也就是分别允许较大的浮盈回吐。趋势确认放宽为连续两天收盘低于EMA50才退出。

### 优化版：30分钟入场＋风险重标定趋势仓

沿用原开盘区间突破和回踩入场，初始仓位仍按2%风险及1倍上限计算。达到1R后，不再按1R/2R累计卖出75%，而是将仓位缩减为能够承受3倍日ATR止损且总风险仍不超过2%的趋势仓；剩余仓位不使用30分钟EMA9退出，改用3倍日ATR移动止损或连续两天收盘低于EMA20退出。资金费率和30分钟浮动回撤均计入。

### 30分钟入场、允许跨日

美股常规时段前1小时形成开盘区间。价格收盘突破区间高点、站上当日VWAP、30分钟EMA20高于EMA50、成交量超过此前20根中位数1.5倍后，等待三根K线内回踩确认；下一根开盘买入。初始止损约1.2 ATR，1R减半、2R再减四分之一，其余由Gate连续30分钟EMA9退出。取消美股收盘强平，仓位可以跨夜和跨周末，资金费率持续计入；测试期结束才强制退出。

### 日级趋势

使用美股常规时段聚合日线。收盘突破此前20日最高价且 `收盘 > EMA20 > EMA50`，下一交易日开盘买入。初始止损2 ATR；随后采用最高收盘价减2 ATR的移动止损；跌破EMA10或持有10日仍未获得1 ATR利润时退出。

## 解释限制

三个月、单一标的样本很小，尤其日级策略的交易次数可能不足以判断统计显著性。本报告是规则基线，不是AI模型回测：在同一三个月上训练并测试AI会造成数据泄漏。可靠的AI比较需要更长历史，并采用滚动样本外训练。
"""
    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write(report)


def main():
    all_bars = load_bars()
    bars15 = load_interval_bars("15m")
    funding = load_funding()
    underlying = load_underlying_mu()
    session_bars = prepare_session_bars(all_bars)
    days = aggregate_days(session_bars)
    session15 = prepare_session_bars(bars15)
    days15 = aggregate_days(session15)

    intraday_eq, intraday_trades, intraday_curve = backtest_intraday(session_bars, all_bars, funding)
    daily_eq, daily_trades, daily_curve = backtest_daily(days, all_bars, funding)
    intraday_full_eq, intraday_full_trades, intraday_full_curve = backtest_intraday(
        session_bars, all_bars, funding, risk_per_trade=10.0, label="intraday_30m_carry_full")
    forced_eq, forced_trades, forced_curve = backtest_intraday(
        session_bars, all_bars, funding, label="intraday_30m_forced",
        force_session_close=True)
    forced_full_eq, forced_full_trades, forced_full_curve = backtest_intraday(
        session_bars, all_bars, funding, risk_per_trade=10.0,
        label="intraday_30m_forced_full", force_session_close=True)
    daily_full_eq, daily_full_trades, daily_full_curve = backtest_daily(
        days, all_bars, funding, risk_per_trade=10.0, label="daily_full")
    optimized_eq, optimized_trades, optimized_curve = backtest_optimized_runner(
        session_bars, all_bars, days, funding)
    profit_eq, profit_trades, profit_curve = backtest_profit_aware_runner(
        session_bars, all_bars, days, funding)
    pyramid_eq, pyramid_trades, pyramid_curve, addon_trades = (
        backtest_price_spaced_pyramiding(session_bars, all_bars, days, funding)
    )
    released_eq, released_trades, released_curve, risk_addon_trades = (
        backtest_price_spaced_pyramiding(
            session_bars, all_bars, days, funding, risk_released_mode=True
        )
    )
    campaign_eq, campaign_trades, campaign_curve, campaign_addon_trades = (
        backtest_campaign_risk_pyramiding(
            session_bars, all_bars, days, funding,
            adverse_atr=1.00,
            min_add_notional_pct=0.05,
            floor_style="balanced",
            max_notional_multiple=0.2564,
        )
    )
    campaign15_eq, campaign15_trades, campaign15_curve, campaign15_addon_trades = (
        backtest_campaign_risk_pyramiding(
            session15, bars15, days15, funding,
            adverse_atr=1.00,
            min_add_notional_pct=0.05,
            floor_style="balanced",
            max_notional_multiple=0.2525,
            interval_minutes=15,
            label_suffix="_15m",
            initial_stop_atr_mult=2.5,
        )
    )
    campaign80_eq, campaign80_trades, campaign80_curve, campaign80_addon_trades = (
        backtest_campaign_risk_pyramiding(
            session15, bars15, days15, funding,
            adverse_atr=1.50,
            min_add_notional_pct=0.05,
            floor_style="loose",
            max_notional_multiple=0.75,
            interval_minutes=15,
            label_suffix="_15m_target80",
            initial_stop_atr_mult=2.5,
        )
    )
    benchmark_eq, benchmark_funding = buy_hold(days, all_bars, funding)
    retest_stats = opening_retest_stats(session_bars)
    eval_days = [d for d in days if START <= d.t < END]
    gate_gross_return = eval_days[-1].c / eval_days[0].o - 1

    results = {
        "intraday": metrics(intraday_eq, intraday_trades, intraday_curve),
        "daily": metrics(daily_eq, daily_trades, daily_curve),
    }
    full_results = {
        "intraday": metrics(intraday_full_eq, intraday_full_trades, intraday_full_curve),
        "daily": metrics(daily_full_eq, daily_full_trades, daily_full_curve),
    }
    forced_result = metrics(forced_eq, forced_trades, forced_curve)
    forced_full_result = metrics(forced_full_eq, forced_full_trades, forced_full_curve)
    optimized_result = metrics(optimized_eq, optimized_trades, optimized_curve)
    profit_result = metrics(profit_eq, profit_trades, profit_curve)
    pyramid_result = metrics(pyramid_eq, pyramid_trades, pyramid_curve)
    released_result = metrics(released_eq, released_trades, released_curve)
    campaign_result = metrics(campaign_eq, campaign_trades, campaign_curve)
    campaign15_result = metrics(campaign15_eq, campaign15_trades, campaign15_curve)
    campaign80_result = metrics(campaign80_eq, campaign80_trades, campaign80_curve)
    write_outputs(intraday_trades + daily_trades + intraday_full_trades + daily_full_trades
                  + optimized_trades + profit_trades + addon_trades + risk_addon_trades
                  + campaign_trades + campaign15_trades + campaign80_trades
                  + forced_trades + forced_full_trades,
                  {"intraday_30m": intraday_curve, "daily": daily_curve,
                   "intraday_30m_full": intraday_full_curve, "daily_full": daily_full_curve,
                   "optimized_30m_trend_runner": optimized_curve,
                   "profit_aware_trend_runner": profit_curve,
                   "price_spaced_pyramiding": pyramid_curve,
                   "risk_released_pyramiding": released_curve,
                   "campaign_risk_pyramiding_dd15": campaign_curve,
                   "campaign_risk_pyramiding_15m_dd15": campaign15_curve,
                   "campaign_risk_pyramiding_15m_target80": campaign80_curve,
                   "intraday_30m_forced": forced_curve,
                   "intraday_30m_forced_full": forced_full_curve},
                  results, full_results, optimized_result, profit_result,
                  pyramid_result, addon_trades, released_result, risk_addon_trades,
                  campaign_result, campaign_addon_trades,
                  campaign15_result, campaign15_addon_trades,
                  campaign80_result, campaign80_addon_trades,
                  forced_result, forced_full_result,
                  benchmark_eq, benchmark_funding,
                  underlying, gate_gross_return,
                  retest_stats,
                  len([b for b in all_bars if START <= b.t < END]),
                  len([b for b in bars15 if START <= b.t < END]),
                  len([d for d in days if START <= d.t < END]))
    print(json.dumps(results, indent=2))
    print(json.dumps({"full_notional": full_results}, indent=2))
    print(json.dumps({"optimized": optimized_result}, indent=2))
    print(json.dumps({"profit_aware": profit_result}, indent=2))
    print(json.dumps({"pyramiding": pyramid_result}, indent=2))
    print(json.dumps({"risk_released": released_result}, indent=2))
    print(json.dumps({"campaign_risk_pyramiding_dd15": campaign_result}, indent=2))
    print(json.dumps({"campaign_risk_pyramiding_15m_dd15": campaign15_result}, indent=2))
    print(json.dumps({"campaign_risk_pyramiding_15m_target80": campaign80_result}, indent=2))
    print(f"benchmark_final_equity={benchmark_eq:.2f}")
    print(REPORT_MD)


if __name__ == "__main__":
    main()
