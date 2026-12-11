#!/usr/bin/env python3
"""Weekly job: a calculated 1-5 rating for each fund, ranked against the other funds in its own SEBI sub-category.

There is no free official star rating, so this works one out from NAV history (mfapi.in):
  score = 50% risk-adjusted 3-year return (Sharpe-style, 6.5% risk-free) + 25% 3-year CAGR + 25% 5-year CAGR
  (the 3-year CAGR is used for funds younger than 5 years). Funds are ranked inside their sub-category and cut into
  fifths: top fifth = 5, next = 4, and so on. A category needs at least 6 funds with 3 years of history.
Reads fund-data.json (from fetch_fund_data.py) and writes fund-ratings.json. Not investment advice.
"""
import datetime as dt, json, math, os, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from common import write_json

DATA_FILE = os.environ.get("FUND_OUT", "fund-data.json")
OUT_FILE = os.environ.get("RATING_OUT", "fund-ratings.json")
NAV_DIR = os.environ.get("NAV_DIR", "")            # tests only: read NAV from local files instead of mfapi.in
WORKERS = int(os.environ.get("WORKERS", "8"))
RISK_FREE = 6.5
MIN_CATEGORY = 6
SKIP_GROUPS = ("Other Scheme",)                     # ETFs, FoFs, gold etc. are not ranked against active funds


def get_nav(code):
    """[(date, nav)] oldest first, last ~5.3 years."""
    if NAV_DIR:
        j = json.load(open(os.path.join(NAV_DIR, f"{code}.json")))
    else:
        start = (dt.date.today() - dt.timedelta(days=int(365.25 * 5.3))).isoformat()
        for attempt in range(3):
            try:
                req = urllib.request.Request(f"https://api.mfapi.in/mf/{code}?startDate={start}", headers={"User-Agent": "mf-data-bot"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    j = json.loads(r.read())
                break
            except Exception:
                j = None
                time.sleep(3 * (attempt + 1))    # an immediate retry only hits the same busy server
        if not j:
            return None
    out = []
    for row in j.get("data", []):
        try:
            d = dt.datetime.strptime(row["date"], "%d-%m-%Y").date()
            v = float(row["nav"])
            if v > 0:
                out.append((d, v))
        except Exception:
            pass
    out.sort()
    return out


def metrics(series):
    if len(series) < 200:
        return None
    last_d, last_v = series[-1]
    if (dt.date.today() - last_d).days > 30:   # closed or merged fund: old returns must not be ranked
        return None

    def at(years):
        target = last_d - dt.timedelta(days=int(365.25 * years))
        if series[0][0] > target + dt.timedelta(days=7):
            return None
        for d, v in series:
            if d >= target:
                return d, v
        return None

    p3, p5 = at(3), at(5)
    if not p3:
        return None
    cagr = lambda p, y: ((last_v / p[1]) ** (1 / y) - 1) * 100
    window = [v for d, v in series if d >= p3[0]]
    rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window))]
    if len(rets) < 100:
        return None
    mean = sum(rets) / len(rets)
    vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(252) * 100
    c3 = cagr(p3, 3)
    return {"c3": c3, "c5": cagr(p5, 5) if p5 else None, "vol": vol, "sharpe": (c3 - RISK_FREE) / vol if vol > 0 else None}


def pct_rank(values):
    """0..1 percentile for each value (ties share the average rank)."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = ((i + j) / 2) / max(len(values) - 1, 1)
        i = j + 1
    return out


def main():
    data = json.load(open(DATA_FILE, encoding="utf-8"))
    funds = {k: f for k, f in data["funds"].items() if f.get("rep") and f.get("cat") and f.get("grp") not in SKIP_GROUPS}
    print(f"{len(funds)} funds to rate")
    series, done = {}, 0
    with ThreadPoolExecutor(WORKERS) as pool:
        futs = {pool.submit(get_nav, f["rep"]): k for k, f in funds.items()}
        for fut in as_completed(futs):
            try:
                s = fut.result()
            except Exception:
                s = None
            m = metrics(s) if s else None
            if m and m["sharpe"] is not None:
                series[futs[fut]] = m
            done += 1
            if done % 200 == 0:
                print(f"  {done}/{len(funds)} fetched, {len(series)} usable")
    if len(series) < 0.5 * len(funds):
        sys.exit(f"Only {len(series)} of {len(funds)} funds had usable history; keeping the previous file.")

    by_cat = {}
    for k, m in series.items():
        by_cat.setdefault(funds[k]["cat"], []).append(k)
    ratings = {}
    for cat, keys in by_cat.items():
        if len(keys) < MIN_CATEGORY:
            continue
        sh = pct_rank([series[k]["sharpe"] for k in keys])
        c3 = pct_rank([series[k]["c3"] for k in keys])
        c5 = pct_rank([series[k]["c5"] if series[k]["c5"] is not None else series[k]["c3"] for k in keys])
        score = [0.5 * a + 0.25 * b + 0.25 * c for a, b, c in zip(sh, c3, c5)]
        ranked = sorted(range(len(keys)), key=lambda i: -score[i])
        for pos, i in enumerate(ranked):
            stars = 5 - min(4, int(pos / len(keys) * 5))
            ratings[keys[i]] = {"s": stars, "n": len(keys), "c": cat}
    out = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "method": "Calculated: 50% risk-adjusted 3Y return, 25% 3Y CAGR, 25% 5Y CAGR, ranked within SEBI sub-category", "ratings": ratings}
    write_json(OUT_FILE, out)
    dist = {s: sum(1 for r in ratings.values() if r["s"] == s) for s in range(1, 6)}
    print(f"Wrote {OUT_FILE}: {len(ratings)} funds rated in {len(by_cat)} categories; stars {dist}")


if __name__ == "__main__":
    main()
