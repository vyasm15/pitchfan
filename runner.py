"""
All-day market runner. Starts once in the morning, then scans right after each candle closes.
It only decides WHEN to scan; the stock rules are unchanged in run_scan.py.

    python runner.py --plan fibo --until 12:30     # first job of the day
    python runner.py --plan fibo --until 16:05     # second job (GitHub stops a job after 6 hours)
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OPEN, CLOSE = (9, 15), (15, 30)
WAIT_AFTER_CLOSE = 90          # seconds after a candle closes before scanning (data arrives)
STATE = "data/runner_state.json"

PLANS = {
    # timeframes scanned during the day, and their candle length in minutes
    "fibo":     {"intraday": {"15m": 15, "1H": 60}},
    "pitchfan": {"intraday": {"1H": 60}},
}


def now():
    return dt.datetime.now(IST)


def at(day, hm):
    return dt.datetime(day.year, day.month, day.day, hm[0], hm[1], tzinfo=IST)


def closes(day, minutes):
    """Candle close times for one timeframe: every `minutes` from the open, plus the 15:30 close."""
    t, end, out = at(day, OPEN), at(day, CLOSE), []
    while True:
        t += dt.timedelta(minutes=minutes)
        if t >= end:
            out.append(end)
            return out
        out.append(t)


def timetable(day, plan):
    """[(scan time, [timeframes])] for the day, in order."""
    slots = {}
    for tf, m in PLANS[plan]["intraday"].items():
        for c in closes(day, m):
            slots.setdefault(c, []).append(tf)
    table = [(c + dt.timedelta(seconds=WAIT_AFTER_CLOSE), tfs) for c, tfs in sorted(slots.items())]
    last_t, last_tfs = table[-1]
    table[-1] = (last_t, last_tfs + ["D", "W"])      # after the close: daily and weekly too
    return table


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    os.makedirs("data", exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(st, f, indent=1)


def scan(tfs, first):
    env = dict(os.environ)
    if not first:
        env["GITHUB_EVENT_NAME"] = "schedule"     # Telegram test message only once per run
    t0 = time.time()
    r = subprocess.run([sys.executable, "run_scan.py", "--tf", ",".join(tfs)], env=env)
    print(f"[{now():%H:%M:%S}] scanned {','.join(tfs)} in {time.time() - t0:.0f}s (exit {r.returncode})", flush=True)


def publish(msg):
    """Commit results; if someone else pushed meanwhile, keep our data files."""
    cmds = [["git", "add", "-A", "data", "charts", "symbols.txt"],
            ["git", "commit", "-q", "-m", msg]]
    for c in cmds:
        if subprocess.run(c).returncode != 0:
            return
    for _ in range(3):
        if subprocess.run(["git", "pull", "-q", "--rebase", "-X", "theirs", "origin", "main"]).returncode != 0:
            subprocess.run(["git", "rebase", "--abort"])
        if subprocess.run(["git", "push", "-q", "origin", "HEAD:main"]).returncode == 0:
            return
        time.sleep(5)
    print("push failed; results will go out with the next scan", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True, choices=PLANS)
    ap.add_argument("--until", default="16:05", help="stop this job at this IST time (HH:MM)")
    ap.add_argument("--max-minutes", type=int, default=340, help="stop before GitHub's 6-hour job limit")
    args = ap.parse_args()

    start = now()
    day = start.date()
    stop = min(at(day, tuple(int(x) for x in args.until.split(":"))), start + dt.timedelta(minutes=args.max_minutes))
    if start.weekday() >= 5:
        print("weekend: nothing to do"); return
    st = load_state()
    table = timetable(day, args.plan)
    done_upto = st.get("last_slot") if st.get("day") == str(day) else None

    pending = [(t, tfs) for t, tfs in table if done_upto is None or t.isoformat() > done_upto]
    if not pending:
        print("today's scans are all done"); return

    # starting late: catch up at once with everything already due
    due = [x for x in pending if x[0] <= now()]
    first = True
    if due:
        tfs = sorted({tf for _, tfs in due for tf in tfs}, key=["15m", "1H", "D", "W"].index)
        print(f"[{now():%H:%M:%S}] catching up: {len(due)} scan slot(s) already due", flush=True)
        scan(tfs, first); first = False
        st = {"day": str(day), "last_slot": due[-1][0].isoformat()}; save_state(st)
        publish(f"scan {now():%Y-%m-%d_%H%M} IST")
        pending = pending[len(due):]

    for t, tfs in pending:
        if t > stop:
            print(f"[{now():%H:%M:%S}] handing over to the next job"); return
        wait = (t - now()).total_seconds()
        if wait > 0:
            print(f"[{now():%H:%M:%S}] next scan {','.join(tfs)} at {t:%H:%M:%S}", flush=True)
            time.sleep(wait)
        scan(tfs, first); first = False
        st = {"day": str(day), "last_slot": t.isoformat()}; save_state(st)
        publish(f"scan {now():%Y-%m-%d_%H%M} IST")
    print(f"[{now():%H:%M:%S}] market day finished")


if __name__ == "__main__":
    main()
