"""Pitchfan reversal rules (core). See README.md for the rules."""

import argparse
import math
import os
import sys
from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- settings
# Each timeframe can have its own settings. Tune these after checking results.
SETTINGS = {
    #       pivot candles  min downtrend %  lookback for downtrend  max wait after C  hug ratio
    "W":  dict(pl=3, pr=2, min_down=20.0, down_lookback=52,  max_wait=20, hug=0.7, min_ab=5.0),
    "D":  dict(pl=3, pr=2, min_down=15.0, down_lookback=120, max_wait=30, hug=0.7, min_ab=3.0),
    "1H": dict(pl=3, pr=2, min_down=6.0,  down_lookback=150, max_wait=40, hug=0.7, min_ab=1.5),
}
LEVELS = (0.0, 0.25, 0.5, 0.75, 1.0)
TOUCH_TOL = 0.001  # 0.1% tolerance for "touching" a line


@dataclass
class Setup:
    symbol: str
    tf: str
    status: str            # HIGH / LOW / FAIL / WAITING
    reason: str
    a_date: str
    a_low: float
    b_date: str
    b_high: float
    c_date: str
    c_low: float
    signal_date: str = ""
    signal_close: float = float("nan")
    l50_at_signal: float = float("nan")
    stop_ref: float = float("nan")   # C low = level that invalidates the structure
    bars_ago: int = -1
    hug_ratio: float = 0.0


# ---------------------------------------------------------------- geometry
def fan_value(ia, pa, ib, pb, ic, pc, k, i):
    """Price of fan line k (0..1) at bar index i, in log space."""
    la, lb, lc = math.log(pa), math.log(pb), math.log(pc)
    x = ib + k * (ic - ib)
    y = lb + k * (lc - lb)
    slope = (y - la) / (x - ia)
    return math.exp(la + slope * (i - ia))


def diag_value(ib, pb, ic, pc, i):
    lb, lc = math.log(pb), math.log(pc)
    return math.exp(lb + (lc - lb) * (i - ib) / (ic - ib))


# ---------------------------------------------------------------- pivots
def pivots(high, low, pl, pr):
    n = len(high)
    ph, plo = [], []
    for i in range(pl, n - pr):
        h, l = high[i], low[i]
        if h == max(high[i - pl:i + pr + 1]) and h > max(high[i - pl:i]):
            ph.append(i)
        if l == min(low[i - pl:i + pr + 1]) and l < min(low[i - pl:i]):
            plo.append(i)
    return ph, plo


# ---------------------------------------------------------------- core
def evaluate(df, ia, ib, ic, cfg):
    """Apply your rules to candles after C. Returns (status, reason, signal_index, hug)."""
    H, L, C = df["High"].values, df["Low"].values, df["Close"].values
    pa, pb, pc = L[ia], H[ib], L[ic]

    # how well did the pullback B->C hug the diagonal?
    touched = 0
    for j in range(ib + 1, ic):
        d = diag_value(ib, pb, ic, pc, j)
        if L[j] <= d * (1 + TOUCH_TOL) and H[j] >= d * (1 - TOUCH_TOL):
            touched += 1
    n_pull = max(ic - ib - 1, 1)
    hug = touched / n_pull if ic - ib > 1 else 1.0
    hug_ok = hug >= cfg["hug"]

    high_alive = True
    end = min(len(df), ic + 1 + cfg["max_wait"])
    for j in range(ic + 1, end):
        l50 = fan_value(ia, pa, ib, pb, ic, pc, 0.5, j)
        l75 = fan_value(ia, pa, ib, pb, ic, pc, 0.75, j)
        if L[j] < pc:
            return "FAIL", "broke below C before reaching L50", j, hug
        if H[j] >= l50 * (1 - TOUCH_TOL):
            if C[j] > l50:
                if high_alive:
                    return "HIGH", "closed above L50 without touching L75 first", j, hug
                if hug_ok:
                    return "LOW", "touched L75 first, pullback hugged diagonal, closed above L50", j, hug
                return "FAIL", "touched L75 first and pullback did not hug diagonal", j, hug
            return "FAIL", "reached L50 but did not close above it", j, hug
        if H[j] >= l75 * (1 - TOUCH_TOL):
            high_alive = False
    if end >= len(df):
        return "WAITING", ("watching - L75 already touched (only LOW possible)" if not high_alive
                           else "watching - HIGH still possible"), -1, hug
    return "FAIL", "no L50 cross within max wait", -1, hug


def find_setups(df, symbol, tf, cfg):
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    if len(df) < 40:
        return []
    H, L = df["High"].values, df["Low"].values
    ph, plo = pivots(H, L, cfg["pl"], cfg["pr"])
    # the last C may be confirmed only by 'pr' candles; allow it
    setups = []
    for ia in plo:
        # considerable downtrend before A
        lb = max(0, ia - cfg["down_lookback"])
        prior_high = H[lb:ia].max() if ia > lb else H[ia]
        if (prior_high - L[ia]) / prior_high * 100 < cfg["min_down"]:
            continue
        # B = first pivot high after A
        bs = [i for i in ph if i > ia]
        if not bs:
            continue
        ib = bs[0]
        if L[ia:ib + 1].min() < L[ia]:          # new low before B -> A not valid
            continue
        if (H[ib] - L[ia]) / L[ia] * 100 < cfg["min_ab"]:
            continue
        # C = first pivot low after B, above A, and B stays the highest point
        cs = [i for i in plo if i > ib]
        if not cs:
            continue
        ic = cs[0]
        if L[ic] <= L[ia] or H[ib:ic + 1].max() > H[ib]:
            continue
        status, reason, js, hug = evaluate(df, ia, ib, ic, cfg)
        idx = df.index
        s = Setup(symbol, tf, status, reason,
                  str(idx[ia])[:16], round(float(L[ia]), 2),
                  str(idx[ib])[:16], round(float(H[ib]), 2),
                  str(idx[ic])[:16], round(float(L[ic]), 2),
                  stop_ref=round(float(L[ic]), 2), hug_ratio=round(hug, 2))
        if js >= 0:
            s.signal_date = str(idx[js])[:16]
            s.signal_close = round(float(df["Close"].values[js]), 2)
            s.l50_at_signal = round(fan_value(ia, L[ia], ib, H[ib], ic, L[ic], 0.5, js), 2)
            s.bars_ago = len(df) - 1 - js
        s._idx = (ia, ib, ic, js)
        setups.append(s)
    return setups


# ---------------------------------------------------------------- plot
def plot_setup(df, s, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ia, ib, ic, js = s._idx
    lo = max(0, ia - 30)
    hi = min(len(df), (js if js >= 0 else ic) + 25)
    d = df.iloc[lo:hi]
    x = np.arange(lo, hi)
    fig, ax = plt.subplots(figsize=(9, 5))
    for xi, (o, h, l, c) in zip(x, d[["Open", "High", "Low", "Close"]].values):
        col = "#26a69a" if c >= o else "#ef5350"
        ax.vlines(xi, l, h, color=col, lw=1)
        ax.vlines(xi, min(o, c), max(o, c), color=col, lw=4)
    L, H = df["Low"].values, df["High"].values
    cols = {0.0: "#2962ff", 0.25: "#4fc3f7", 0.5: "#8d3b4a", 0.75: "#4fc3f7", 1.0: "#2962ff"}
    xs = np.arange(ia, hi)
    for k in LEVELS:
        ax.plot(xs, [fan_value(ia, L[ia], ib, H[ib], ic, L[ic], k, i) for i in xs],
                color=cols[k], lw=2 if k == 0.5 else 1.2, label=f"L{int(k*100)}")
    ax.plot([ib, ic], [H[ib], L[ic]], color="#8d3b4a", lw=2, ls="--", label="diagonal B-C")
    for name, i, p in (("A", ia, L[ia]), ("B", ib, H[ib]), ("C", ic, L[ic])):
        ax.annotate(name, (i, p), fontsize=12, fontweight="bold", color="red")
    if js >= 0:
        ax.annotate(s.status, (js, df["Close"].values[js]), xytext=(js, df["High"].values[js] * 1.05),
                    arrowprops=dict(arrowstyle="->"), fontsize=11, fontweight="bold")
    ax.set_yscale("log")
    from matplotlib.ticker import ScalarFormatter, NullFormatter
    ax.yaxis.set_major_formatter(ScalarFormatter()); ax.yaxis.set_minor_formatter(ScalarFormatter())
    ax.set_ylim(d["Low"].min() * 0.95, d["High"].max() * 1.08)
    ax.set_title(f"{s.symbol} {s.tf}  {s.status}: {s.reason}")
    step = max(1, len(x) // 12)
    ax.set_xticks(x[::step])
    ax.set_xticklabels([str(t)[:10] for t in d.index[::step]], rotation=30, fontsize=8)
    ax.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


