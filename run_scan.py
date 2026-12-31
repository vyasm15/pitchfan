"""
Runs the pitchfan scan on Nifty 500, writes results for the phone page
(data/*.json, charts/*.png) and sends new signals to Telegram.

    python run_scan.py --tf 1H          # hourly only (during market hours)
    python run_scan.py --tf D,W,1H      # everything (after market close)
"""
import argparse
import datetime as dt
import glob
import io
import json
import math
import os
import time

import pandas as pd
import requests

from pitchfan import SETTINGS, fan_value, find_setups, plot_setup

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DATA, CHARTS = "data", "charts"
PERIOD = {"D": ("2y", "1d"), "W": ("10y", "1wk"), "1H": ("180d", "60m")}
RECENT = {"D": 3, "W": 2, "1H": 4}          # a signal counts as "new" for this many candles
TF_NAME = {"D": "Daily", "W": "Weekly", "1H": "Hourly"}
MAX_WATCH_CHARTS = 40
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


# ---------------------------------------------------------------- symbols
def symbols():
    urls = ["https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
            "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"]
    for u in urls:
        try:
            r = requests.get(u, headers=UA, timeout=20)
            r.raise_for_status()
            syms = pd.read_csv(io.StringIO(r.text))["Symbol"].dropna().str.strip().tolist()
            if len(syms) > 400:
                with open("symbols.txt", "w") as f:
                    f.write("\n".join(syms))
                print(f"Nifty 500 list: {len(syms)} symbols from {u}")
                return syms
        except Exception as e:
            print("symbol list failed:", u, e)
    if not os.path.exists("symbols.txt"):
        raise SystemExit("Could not download the Nifty 500 list. Upload a symbols.txt file "
                         "(one NSE symbol per line, e.g. MCX) to the repository and run again.")
    with open("symbols.txt") as f:   # last saved copy
        syms = [s.strip() for s in f if s.strip() and not s.startswith("#")]
    print(f"Using saved symbols.txt ({len(syms)} symbols)")
    return syms


# ---------------------------------------------------------------- prices
def download(syms, tf):
    import yfinance as yf
    period, interval = PERIOD[tf]
    out = {}
    for i in range(0, len(syms), 100):
        batch = syms[i:i + 100]
        ticks = [s + ".NS" for s in batch]
        for attempt in range(3):
            try:
                df = yf.download(ticks, period=period, interval=interval, group_by="ticker",
                                 auto_adjust=False, threads=True, progress=False)
                break
            except Exception as e:
                print("download retry", attempt, e)
                time.sleep(5)
        else:
            continue
        for s, t in zip(batch, ticks):
            try:
                d = df[t] if len(ticks) > 1 else df
                d = d[["Open", "High", "Low", "Close"]].dropna()
                if len(d) > 40:
                    out[s] = drop_unfinished(d, tf)
            except Exception:
                pass
    last = max((v.index[-1] for v in out.values()), default=None)
    print(f"{tf}: prices for {len(out)}/{len(syms)} symbols, last finished candle {last}")
    return out


def drop_unfinished(d, tf):
    """Signals must use finished candles only (close above L50)."""
    idx = d.index
    if idx.tz is None:
        idx = idx.tz_localize(IST)
    else:
        idx = idx.tz_convert(IST)
    d = d.copy()
    d.index = idx
    last = idx[-1]
    now = dt.datetime.now(IST)
    if tf == "1H":
        end = min(last + pd.Timedelta(minutes=60), last.normalize() + pd.Timedelta(hours=15, minutes=30))
    elif tf == "D":
        end = last.normalize() + pd.Timedelta(hours=15, minutes=30)
    else:  # weekly candle starts Monday, ends Friday 15:30
        end = last.normalize() + pd.Timedelta(days=4, hours=15, minutes=30)
    if now < end + pd.Timedelta(minutes=1):
        d = d.iloc[:-1]
    return d


# ---------------------------------------------------------------- telegram
def telegram(text, photo=None):
    """Send a message. Returns True if Telegram accepted it, False if it failed,
    None if Telegram is not configured (no token)."""
    tok = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not tok:
        print("Telegram: TELEGRAM_TOKEN secret is empty or missing - not sending")
        return None
    base = f"https://api.telegram.org/bot{tok}"
    if not chat:
        try:
            ups = requests.get(base + "/getUpdates", timeout=20).json().get("result", [])
            chats = [u.get("message", u.get("my_chat_member", {})).get("chat", {}).get("id") for u in ups]
            chats = [c for c in chats if c]
            chat = str(chats[-1]) if chats else ""
            print("Telegram chat id found:", chat or "none - send /start to your bot first")
        except Exception as e:
            print("Telegram getUpdates failed:", e)
        if not chat:
            return False
    try:
        if photo and os.path.exists(photo):
            with open(photo, "rb") as f:
                r = requests.post(base + "/sendPhoto", data={"chat_id": chat, "caption": text, "parse_mode": "HTML"},
                                  files={"photo": f}, timeout=30)
        else:
            r = requests.post(base + "/sendMessage", data={"chat_id": chat, "text": text, "parse_mode": "HTML"},
                              timeout=30)
        try:
            j = r.json()
        except Exception:
            j = {}
        if r.status_code == 200 and j.get("ok"):
            return True
        tg_note(f"alert send FAILED (HTTP {r.status_code}): {j.get('description') or r.text[:200]}")
        if r.status_code == 401 or r.status_code == 404:
            print("  -> TELEGRAM_TOKEN looks wrong. Copy the token from @BotFather again.")
        elif "chat not found" in str(j.get("description", "")).lower():
            print("  -> TELEGRAM_CHAT_ID is wrong, or you have not pressed Start in your bot yet.")
        elif "blocked" in str(j.get("description", "")).lower():
            print("  -> You have blocked the bot. Unblock it and press Start.")
        return False
    except Exception as e:
        print("Telegram send failed:", e)
        return False


TG_LOG = []
SEEN = []   # signals already added to history (separate from Telegram 'sent')


def tg_note(msg):
    print(msg)
    TG_LOG.append(msg)


def telegram_check():
    import re
    tok = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    tg_note(f"token: {'set' if tok else 'MISSING'}"
            + (f", length {len(tok)}, format {'OK' if re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]{30,}', tok) else 'NOT like 123456:ABC...'}" if tok else ""))
    tg_note(f"chat id: {'set' if chat else 'MISSING'}"
            + (f", {'numeric OK' if re.fullmatch(r'-?[0-9]+', chat) else 'NOT a number'}, {len(chat.lstrip('-'))} digits" if chat else ""))
    if not tok:
        return
    base = f"https://api.telegram.org/bot{tok}"
    try:
        j = requests.get(base + "/getMe", timeout=20).json()
        tg_note("getMe: OK, bot @" + j["result"].get("username", "?") if j.get("ok") else f"getMe: token rejected -> {j.get('description')}")
        if not j.get("ok"):
            return
        ups = requests.get(base + "/getUpdates", timeout=20).json().get("result", [])
        ids = sorted({str(u.get("message", u.get("my_chat_member", {})).get("chat", {}).get("id")) for u in ups} - {"None"})
        tg_note(f"getUpdates: {len(ups)} recent updates; people who messaged the bot: {len(ids)}"
                + (f"; chat id matches one of them: {chat in ids}" if chat else ""))
        if not chat and ids:
            tg_note(f"chat id found: {ids[-1]}  -> add it as the TELEGRAM_CHAT_ID secret")
        target = chat or (ids[-1] if ids else "")
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and target:
            # manual runs only: confirm Telegram works (scheduled runs stay quiet)
            j = requests.post(base + "/sendMessage", data={"chat_id": target, "text":
                "Pitchfan scanner: manual run started, Telegram is connected. New signals are sent once; "
                "signals already sent are not repeated."}, timeout=20).json()
            tg_note("test message: SENT" if j.get("ok") else f"test message: FAILED -> {j.get('description')}")
    except Exception as e:
        tg_note(f"check failed: {e}")


def save_tg_log():
    try:
        with open(f"{DATA}/telegram_status.txt", "w") as f:
            f.write(dt.datetime.now(IST).strftime("%Y-%m-%d %H:%M IST") + "\n" + "\n".join(TG_LOG) + "\n")
    except Exception as e:
        print("could not write telegram_status:", e)


# ---------------------------------------------------------------- helpers
def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    with open(path, "w") as f:
        json.dump(obj, f, indent=1, default=str)


def money(x):
    return f"{x:,.2f}"


# ---------------------------------------------------------------- main
def scan_tf(tf, syms, sent, history, prices=None):
    cfg = SETTINGS[tf]
    prices = prices if prices is not None else download(syms, tf)
    for f in glob.glob(f"{CHARTS}/{tf}_*.png"):
        os.remove(f)
    signals, watching = [], []
    for sym, df in prices.items():
        try:
            setups = find_setups(df, sym, tf, cfg)
        except Exception as e:
            print(sym, tf, "error", e)
            continue
        last_close = float(df["Close"].iloc[-1])
        for s in setups:
            ia, ib, ic, js = s._idx
            row = {"symbol": sym, "tf": tf, "status": s.status, "reason": s.reason,
                   "a": [s.a_date[:16], s.a_low], "b": [s.b_date[:16], s.b_high], "c": [s.c_date[:16], s.c_low],
                   "hug": s.hug_ratio, "top": [getattr(s, "top_date", "")[:16], getattr(s, "top_high", None)],
                   "last_close": round(last_close, 2)}
            if s.status in ("HIGH", "LOW") and 0 <= s.bars_ago < RECENT[tf]:
                row.update(signal_date=s.signal_date, signal_close=s.signal_close, l50=s.l50_at_signal,
                           bars_ago=s.bars_ago, risk_pct=round((s.signal_close - s.c_low) / s.signal_close * 100, 2))
                chart = f"{CHARTS}/{tf}_{sym}_{s.c_date[:10]}.png"
                plot_setup(df, s, chart)
                row["chart"] = chart
                signals.append(row)
                key = f"{sym}|{tf}|{s.c_date}|{s.status}"
                if key not in sent:
                    word = "HIGH probability BUY" if s.status == "HIGH" else "LOW probability BUY"
                    ok = telegram(f"<b>{word}</b>\n<b>{sym}</b> · {TF_NAME[tf]}\n"
                                  f"Signal candle {s.signal_date[:16]}  close {money(s.signal_close)}\n"
                                  f"L50 {money(s.l50_at_signal)} · C (stop ref) {money(s.c_low)}  "
                                  f"(-{row['risk_pct']}%)", chart)
                    if ok is True:   # only count it as sent when Telegram accepted it
                        sent.append(key)
                if key not in SEEN:
                    SEEN.append(key)
                    history.insert(0, {**row, "found": dt.datetime.now(IST).strftime("%Y-%m-%d %H:%M")})
            elif s.status == "WAITING":
                i = len(df) - 1
                l50 = fan_value(ia, s.a_low, ib, s.b_high, ic, s.c_low, 0.5, i)
                l50_next = fan_value(ia, s.a_low, ib, s.b_high, ic, s.c_low, 0.5, i + 1)
                row.update(l50_now=round(l50, 2), to_l50_pct=round((l50 - last_close) / last_close * 100, 2),
                           high_possible=s.reason.endswith("HIGH still possible"), c_bars_ago=i - ic,
                           # for the live trader: L50 moves by this log-step per candle; last finished candle
                           l50_logslope=math.log(l50_next / l50), last_candle=str(df.index[-1])[:16],
                           hug_ok=s.hug_ratio >= cfg["hug"])
                watching.append(row)
    watching.sort(key=lambda r: (not r["high_possible"], r["to_l50_pct"]))
    for r in watching[:MAX_WATCH_CHARTS]:
        df = prices[r["symbol"]]
        for s in find_setups(df, r["symbol"], tf, cfg):
            if s.status == "WAITING" and s.c_date[:16] == r["c"][0]:
                chart = f"{CHARTS}/{tf}_{r['symbol']}_{s.c_date[:10]}_w.png"
                plot_setup(df, s, chart)
                r["chart"] = chart
                break
    signals.sort(key=lambda r: (r["status"] != "HIGH", r["bars_ago"]))
    save_json(f"{DATA}/tf_{tf}.json", {
        "tf": tf, "updated": dt.datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
        "scanned": len(prices), "signals": signals, "watching": watching})
    print(f"{tf}: {len(signals)} signals, {len(watching)} watching")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", default="D,W,1H")
    args = ap.parse_args()
    telegram_check()
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(CHARTS, exist_ok=True)
    syms = symbols()
    sent = load_json(f"{DATA}/sent.json", [])
    history = load_json(f"{DATA}/history.json", [])
    SEEN.extend(load_json(f"{DATA}/seen.json", None) or list(sent))   # first time: everything already in history
    for tf in [t.strip().upper() for t in args.tf.split(",") if t.strip()]:
        scan_tf(tf, syms, sent, history)
    save_json(f"{DATA}/sent.json", sent[-3000:])
    save_json(f"{DATA}/seen.json", SEEN[-3000:])
    save_json(f"{DATA}/history.json", history[:300])
    save_tg_log()


if __name__ == "__main__":
    main()
