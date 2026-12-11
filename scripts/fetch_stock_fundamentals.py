#!/usr/bin/env python3
"""Daily job: P/E, P/B and dividend yield for every Indian stock that mutual funds hold.

Reads the list of held stocks (by ISIN) from the Capital Friends open dataset, finds each stock's
Yahoo Finance symbol, fetches its numbers and writes stock-fundamentals.json for the web page.

Files in the repo root:
  stock-fundamentals.json   the output the page reads
  symbol-map.json           ISIN -> Yahoo symbol, saved so each stock is only looked up once
"""
import csv, datetime as dt, io, json, os, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from common import write_json

STOCKS_URL = os.environ.get("STOCKS_URL", "https://jagadeeshkmanne.github.io/capital-friends-india-mf-data/v1/latest/stocks.json")
OUT_FILE = os.environ.get("OUT_FILE", "stock-fundamentals.json")
MAP_FILE = os.environ.get("MAP_FILE", "symbol-map.json")
MAX_STOCKS = int(os.environ.get("MAX_STOCKS", "0"))        # 0 = all
SEARCH_LIMIT = int(os.environ.get("SEARCH_LIMIT", "1500"))  # new symbol look-ups per run
WORKERS = int(os.environ.get("WORKERS", "6"))
KEEP_DAYS = 30                                              # drop a stock not refreshed for this long
TODAY = dt.datetime.now(dt.timezone.utc).date()


def fetch(url, timeout=60):
    if os.path.exists(url):
        return open(url, "rb").read()
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; mf-data-bot)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def nse_symbols():
    """ISIN -> SYMBOL.NS from NSE's list of listed equities (empty if NSE blocks us)."""
    try:
        raw = fetch("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv").decode("utf-8", "ignore")
        out = {}
        for row in csv.DictReader(io.StringIO(raw)):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            if row.get("ISIN NUMBER") and row.get("SYMBOL"):
                out[row["ISIN NUMBER"]] = row["SYMBOL"] + ".NS"
        print(f"NSE list: {len(out)} symbols")
        return out
    except Exception as e:
        print("NSE list unavailable:", e)
        return {}


def search_symbol(yf, isin):
    """The symbol, "" if Yahoo has none, or None if the look-up itself failed (try again next run)."""
    try:
        quotes = yf.Search(isin, max_results=6).quotes
    except Exception:
        return None
    for suffix in (".NS", ".BO"):
        for q in quotes or []:
            if str(q.get("symbol", "")).endswith(suffix):
                return q["symbol"]
    return ""


def number(v, lo, hi):
    return round(float(v), 2) if isinstance(v, (int, float)) and lo < v < hi else None


def get_numbers(yf, sym):
    for attempt in range(3):
        try:
            info = yf.Ticker(sym).info or {}
            price = info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose")
            pe, pb = number(info.get("trailingPE"), 0, 1000), number(info.get("priceToBook"), 0, 200)
            if price is None and pe is None and pb is None:
                raise ValueError("empty response")
            # Yahoo omits dividendRate for stocks that pay nothing; yield = annual dividend / price
            dy = None
            if isinstance(price, (int, float)) and price > 0:
                dy = round((info.get("dividendRate") or 0) / price * 100, 2)
                dy = dy if 0 <= dy < 30 else None    # implausible: leave blank rather than show a made-up cap
            return {"pe": pe, "pb": pb, "dy": dy, "t": TODAY.isoformat()}
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return None


def main():
    import yfinance as yf

    stocks = json.loads(fetch(STOCKS_URL))["stocks"]
    stocks = [s for s in stocks if str(s.get("isin", "")).startswith("INE")]
    stocks.sort(key=lambda s: -s.get("schemes", 0))
    if MAX_STOCKS:
        stocks = stocks[:MAX_STOCKS]
    print(f"{len(stocks)} Indian stocks held by mutual funds")

    smap = load_json(MAP_FILE, {})
    missing = [s["isin"] for s in stocks if s["isin"] not in smap]
    if missing:
        nse = nse_symbols()
        for isin in missing:
            if isin in nse:
                smap[isin] = nse[isin]
        searched = 0
        for isin in [i for i in missing if i not in smap]:
            if searched >= SEARCH_LIMIT:
                break
            symbol = search_symbol(yf, isin)
            if symbol is not None:
                smap[isin] = symbol
            searched += 1
        print(f"Symbols: {len(missing)} new, {searched} looked up by search")
    write_json(MAP_FILE, smap, separators=(",", ": "), indent=0, sort_keys=True)

    old = load_json(OUT_FILE, {}).get("stocks", {})
    todo = {s["isin"]: smap[s["isin"]] for s in stocks if smap.get(s["isin"])}
    fresh = {}
    with ThreadPoolExecutor(WORKERS) as pool:
        futs = {pool.submit(get_numbers, yf, sym): isin for isin, sym in todo.items()}
        for i, fut in enumerate(as_completed(futs), 1):
            rec = fut.result()
            if rec:
                fresh[futs[fut]] = rec
            if i % 200 == 0:
                print(f"  {i}/{len(todo)} fetched, {len(fresh)} ok")

    ok_ratio = len(fresh) / max(len(todo), 1)
    print(f"Fetched {len(fresh)} of {len(todo)} ({ok_ratio:.0%})")
    if ok_ratio < 0.5:
        sys.exit("Fewer than half of the stocks came back; keeping the previous file.")

    merged = {}
    for isin, rec in old.items():   # keep yesterday's numbers for stocks that failed today
        try:
            if (TODAY - dt.date.fromisoformat(rec["t"])).days <= KEEP_DAYS:
                merged[isin] = rec
        except Exception:
            pass
    merged.update(fresh)
    out = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "source": "Yahoo Finance via yfinance",
           "count": len(merged), "stocks": dict(sorted(merged.items()))}
    write_json(OUT_FILE, out)
    print("Wrote", OUT_FILE, len(merged), "stocks")


if __name__ == "__main__":
    main()
