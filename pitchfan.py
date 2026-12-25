"""Pitchfan reversal rules (core). See README.md for the rules."""

import math
from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- settings
# All rules are candle counts (no % rules). Tune these after checking results.
#   min_gap    : at least this many candles from the last top to A (your rule: 20)
#   min_rally  : at least this many candles from A to B
#   min_pull   : at least this many candles from B to C
#   c_confirm  : candles after C that must not make a lower low before C counts
#   max_wait   : candles after C to wait for the L50 cross
#   hug        : share of pullback candles B->C that must touch the diagonal (for LOW)
SETTINGS = {
    "W":  dict(min_gap=20, min_rally=3, min_pull=5, c_confirm=2, max_wait=20, hug=0.7),
    "D":  dict(min_gap=20, min_rally=3, min_pull=5, c_confirm=2, max_wait=30, hug=0.7),
    "1H": dict(min_gap=20, min_rally=3, min_pull=5, c_confirm=2, max_wait=40, hug=0.7),
}
TOP_LOOKBACK = 500   # how far back to look for the last top before A
LEVELS = (0.0, 0.25, 0.5, 0.75, 1.0)
TOUCH_TOL = 0.001  # 0.1% tolerance for "touching" a line (this is a drawing tolerance, not a swing rule)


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


# ---------------------------------------------------------------- swings
def last_top(H, L, ia):
    """The top the fall into A started from: highest high since price was last below A."""
    j = ia - 1
    stop = max(0, ia - TOP_LOOKBACK)
    while j > stop and L[j] >= L[ia]:
        j -= 1
    seg = H[j:ia] if ia > j else H[ia:ia + 1]
    return j + int(np.argmax(seg))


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


def _make(df, symbol, tf, ia, ib, ic, it, res):
    status, reason, js, hug = res
    H, L, idx = df["High"].values, df["Low"].values, df.index
    s = Setup(symbol, tf, status, reason,
              str(idx[ia])[:16], round(float(L[ia]), 2),
              str(idx[ib])[:16], round(float(H[ib]), 2),
              str(idx[ic])[:16], round(float(L[ic]), 2),
              stop_ref=round(float(L[ic]), 2), hug_ratio=round(hug, 2))
    s.top_date, s.top_high = str(idx[it])[:16], round(float(H[it]), 2)
    if js >= 0:
        s.signal_date = str(idx[js])[:16]
        s.signal_close = round(float(df["Close"].values[js]), 2)
        s.l50_at_signal = round(fan_value(ia, L[ia], ib, H[ib], ic, L[ic], 0.5, js), 2)
        s.bars_ago = len(df) - 1 - js
    s._idx = (ia, ib, ic, js)
    s._top = it
    return s


def find_setups(df, symbol, tf, cfg):
    """Candle-count rules only.
    Top = highest high since price was last below A.
    A   = a low that is the lowest since the top, with >= min_gap candles from the top to A.
    B   = the highest high after A (it moves up while the rally makes new highs), >= min_rally candles after A.
    C   = the lowest low after B, above A, >= min_pull candles after B, confirmed by c_confirm
          candles without a lower low. If price breaks below C before L50, the next lower low becomes C.
          If price goes above B before C is confirmed, B moves up and the pullback starts again.
          If price goes below A, this A is finished."""
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    n = len(df)
    if n < 40:
        return []
    H, L = df["High"].values, df["Low"].values
    setups = []
    for ia in range(1, n - 1):
        if L[ia] >= L[ia - 1] or L[ia + 1] < L[ia]:   # must be a turning low
            continue
        it = last_top(H, L, ia)
        if ia - it < cfg["min_gap"]:
            continue
        ib, low_so_far, j = ia, math.inf, ia + 1
        while j < n:
            if L[j] < L[ia]:                          # A broken
                break
            if H[j] > H[ib]:                          # new high: B moves up, pullback restarts
                ib, low_so_far = j, math.inf
                j += 1
                continue
            if L[j] < low_so_far:
                low_so_far = L[j]
                cc = j + cfg["c_confirm"]
                if (ib - ia >= cfg["min_rally"] and j - ib >= cfg["min_pull"]
                        and cc < n and L[j + 1:cc + 1].min() > L[j]):
                    res = evaluate(df, ia, ib, j, cfg)
                    if res[0] == "FAIL" and res[1].startswith("broke below C"):
                        j += 1
                        continue                      # lower low: try it as the new C
                    setups.append(_make(df, symbol, tf, ia, ib, j, it, res))
                    break
            j += 1
    return setups


# ---------------------------------------------------------------- plot
def plot_setup(df, s, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ia, ib, ic, js = s._idx
    lo = max(0, getattr(s, '_top', ia) - 10, ia - 80)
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
    marks = [("A", ia, L[ia]), ("B", ib, H[ib]), ("C", ic, L[ic])]
    top_note = ""
    if hasattr(s, "_top"):
        if s._top >= lo:
            marks.append(("Top", s._top, H[s._top]))
        else:
            top_note = f"  (top {str(df.index[s._top])[:10]} at {H[s._top]:.2f}, off chart)"
    for name, i, p in marks:
        ax.annotate(name, (i, p), fontsize=12, fontweight="bold", color="red")
    if js >= 0:
        ax.annotate(s.status, (js, df["Close"].values[js]), xytext=(js, df["High"].values[js] * 1.05),
                    arrowprops=dict(arrowstyle="->"), fontsize=11, fontweight="bold")
    ax.set_yscale("log")
    from matplotlib.ticker import ScalarFormatter, NullFormatter
    ax.yaxis.set_major_formatter(ScalarFormatter()); ax.yaxis.set_minor_formatter(ScalarFormatter())
    ax.set_ylim(d["Low"].min() * 0.95, d["High"].max() * 1.08)
    ax.set_title(f"{s.symbol} {s.tf}  {s.status}: {s.reason}{top_note}", fontsize=10)
    step = max(1, len(x) // 12)
    ax.set_xticks(x[::step])
    ax.set_xticklabels([str(t)[:10] for t in d.index[::step]], rotation=30, fontsize=8)
    ax.legend(loc="lower left", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


