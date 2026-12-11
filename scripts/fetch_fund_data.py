#!/usr/bin/env python3
"""Daily job: fund facts for every live Indian mutual fund, written to fund-data.json.

Source: the free AMFI-based scheme database at api.tigzig.com (no key). One file carries, per scheme code:
fund AUM, expense ratio (Regular and Direct), SEBI riskometer, benchmark, fund managers, exit load,
minimum SIP / lump sum, objective and launch date. Quarterly average AUM comes from the same site's snapshot.

Output (fund-data.json): { "funds": { fundKey: {...} }, "codes": { amfiCode: fundKey } }
Fund-level values repeat on every plan of a fund, so they are stored once per fund.
"""
import csv, datetime as dt, gzip, io, json, math, os, re, sys, urllib.request

from common import write_json

BASE = "https://api.tigzig.com/mf/v1/download/"
DETAILS_URL = os.environ.get("DETAILS_URL", BASE + "scheme_details_latest.csv.gz")
MASTER_URL = os.environ.get("MASTER_URL", BASE + "amfi_nav_master_latest.csv")
OUT_FILE = os.environ.get("FUND_OUT", "fund-data.json")
MIN_ROWS = int(os.environ.get("MIN_ROWS", "3000"))      # refuse to publish a clearly broken download
csv.field_size_limit(sys.maxsize)
SHARDS = 32                                              # the page downloads one small part instead of the whole file
SHARD_DIR = os.environ.get("SHARD_DIR", "fund-data")
LEVELS = ["Low", "Low to Moderate", "Moderate", "Moderately High", "High", "Very High"]


def fetch(url):
    if os.path.exists(url):
        raw = open(url, "rb").read()
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; mf-data-bot)"})
        with urllib.request.urlopen(req, timeout=180) as r:
            raw = r.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8-sig", "ignore")


def read_rows(text):
    return list(csv.DictReader(io.StringIO(text)))


def truthy(v):
    return str(v).strip().lower() in ("true", "1", "t", "yes", "y")


def fnum(v):
    try:
        x = float(str(v).replace(",", "").strip())
        return None if math.isnan(x) or math.isinf(x) else x
    except Exception:
        return None


def code_of(v):
    n = fnum(v)
    return str(int(n)) if n is not None else None


def parse_amount(t):
    """First rupee amount in a sentence like 'Rs. 5,000 and in multiples of Re. 1'."""
    if not t:
        return None
    m = re.search(r"(?:rs\.?|inr|₹)\s*([\d,]+(?:\.\d+)?)", t, re.I) or re.search(r"\b(\d[\d,]{2,})\b", t)
    if not m or is_list(m.group(1)):
        return None                      # several amounts in one: the page shows the filed wording instead
    v = fnum(m.group(1))
    return v if v and v > 0 else None


def is_list(s):
    """'100,100,500,500' is a list (daily, weekly, ...), not one hundred billion."""
    parts = s.strip(",").split(",")
    return len(parts) > 1 and all(len(p) == 3 and p[0] != "0" and int(p) % 50 == 0 for p in parts)


def parse_sip(t):
    """SIP terms come as 'Label: value | Label: value'; take the minimum-amount line."""
    for seg in str(t or "").split("|"):
        label, _, val = seg.partition(":")
        if re.search(r"min", label, re.I) and re.search(r"amount|invest|instal|sip", label, re.I):
            v = parse_amount(val)
            if v:
                return v
    return None


def managers(t):
    names = [re.sub(r"\s*\(since[^)]*\)\s*", "", p).strip() for p in str(t or "").split(";")]
    return ", ".join(n for n in names if n)


def risk_level(*vals):
    for v in vals:
        s = str(v or "").strip()
        if s.lower() in ("", "-", "none", "na", "n/a"):
            continue
        k = re.sub(r"\s*risk\s*$", "", s, flags=re.I).strip().lower()
        for lvl in LEVELS:
            if k == lvl.lower():
                return lvl
        return s
    return None


def lock_in(cat, name, fund_type):
    t = f"{cat or ''} {name or ''}"
    if re.search(r"elss|tax saver|tax saving|long term equity", t, re.I):
        return "3 years (ELSS tax-saver rule)"
    if re.search(r"retirement", t, re.I):
        return "5 years or until retirement age, whichever is earlier"
    if re.search(r"\bchildren|\bchild\b", t, re.I):
        return "5 years or until the child turns 18, whichever is earlier"
    return "None" if "open" in str(fund_type or "").lower() else None


def is_growth(name):
    n = str(name or "").lower()
    return "growth" in n and not re.search(r"idcw|dividend|bonus|payout|reinvest", n)


def main():
    det = read_rows(fetch(DETAILS_URL))
    print(f"details rows: {len(det)}")
    live = [r for r in det if (r.get("source") or "MF").upper() == "MF" and truthy(r.get("is_active", "true"))]
    print(f"live mutual fund schemes: {len(live)}")
    if len(live) < MIN_ROWS:
        sys.exit(f"Only {len(live)} live schemes (need {MIN_ROWS}); keeping the previous file.")

    aaum = {}
    try:
        for m in read_rows(fetch(MASTER_URL)):
            c, v = code_of(m.get("scheme_code")), fnum(m.get("aaum_cr_quarterly_avg"))
            if c and v is not None:
                aaum[c] = (v, m.get("aaum_quarter") or "", m.get("aaum_quarter_end") or "")
        print(f"quarterly average AUM rows: {len(aaum)}")
    except Exception as e:
        print("average AUM snapshot unavailable:", e)

    funds, codes = {}, {}
    for r in live:
        c = code_of(r.get("scheme_code"))
        if not c:
            continue
        fk = (r.get("amfi_ssd_fund_id") or "").strip() or f"c{c}"
        codes[c] = fk
        f = funds.setdefault(fk, {"_codes": []})
        f["_codes"].append((c, r.get("scheme_plan", ""), r.get("scheme_name", "")))

        def put(k, v):
            if v not in (None, "") and k not in f:
                f[k] = v

        put("aum", fnum(r.get("amfi_daily_fund_aum_cr_all_plans")))
        put("aumDate", (r.get("amfi_daily_aum_date") or "")[:10])
        put("terR", fnum(r.get("ter_regular")))
        put("terD", fnum(r.get("ter_direct")))
        put("terDate", (r.get("ter_date") or "")[:10])
        put("risk", risk_level(r.get("ssd_riskometer_level"), r.get("amfi_daily_riskometer"), r.get("ssd_riskometer")))
        put("bench", (r.get("amfi_daily_benchmark") or r.get("ssd_benchmark_tier1_std") or r.get("ssd_benchmark_tier1_filed") or "").strip())
        put("bench2", (r.get("ssd_benchmark_tier2_std") or "").strip())
        put("mgr", managers(r.get("ssd_fund_managers")))
        put("exit", (r.get("ssd_exit_load") or "").strip()[:300])
        lump = parse_amount(r.get("ssd_min_application_amount"))
        put("minLump", lump)
        if lump is None:
            put("lumpTxt", (r.get("ssd_min_application_amount") or "").strip()[:160])
        sip = parse_sip(r.get("ssd_terms_sip"))
        put("minSip", sip)
        if sip is None:
            put("sipTxt", (r.get("ssd_terms_sip") or "").strip()[:160])
        put("lock", lock_in(r.get("category_sub"), r.get("fund_name_latest") or r.get("scheme_name"), r.get("ssd_fund_type")))
        put("obj", (r.get("ssd_objective") or "").strip()[:450])
        put("launch", (r.get("ssd_allotment_date") or "")[:10])
        put("cat", (r.get("category_sub") or "").strip())
        put("grp", (r.get("category_group_clean") or "").strip())

    for fk, f in funds.items():
        members = f.pop("_codes")
        got = [aaum[c] for c, _, _ in members if c in aaum]
        if got:
            f["aaum"] = round(sum(v for v, _, _ in got), 2)
            f["aaumQ"] = got[0][1]
        # representative code for ratings: Direct Growth, else Regular Growth, else any Growth
        pick = lambda plan: next((c for c, p, n in members if p.lower() == plan and is_growth(n)), None)
        f["rep"] = pick("direct") or pick("regular") or next((c for c, _, n in members if is_growth(n)), None)
        for k in [k for k, v in f.items() if v in (None, "", {})]:
            del f[k]

    n = len(funds)
    cov = lambda k: sum(1 for f in funds.values() if k in f)
    print(f"funds: {n}")
    for k, label in [("aum", "daily AUM"), ("aaum", "average AUM"), ("terR", "TER regular"), ("terD", "TER direct"), ("risk", "riskometer"),
                     ("bench", "benchmark"), ("mgr", "managers"), ("exit", "exit load"), ("minSip", "min SIP"), ("minLump", "min lump sum"), ("lock", "lock-in")]:
        print(f"  {label:14s} {cov(k):5d} ({cov(k) / n:.0%})")

    out = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "source": "AMFI data via api.tigzig.com (scheme details and average AUM)", "funds": funds, "codes": codes}
    write_json(OUT_FILE, out, ensure_ascii=False)
    write_shards(funds, codes)
    print("Wrote", OUT_FILE, f"{os.path.getsize(OUT_FILE) / 1e6:.2f} MB and {SHARDS} parts in {SHARD_DIR}/")


def write_shards(funds, codes):
    """Part N holds every scheme code where code % SHARDS == N, plus those funds' details."""
    os.makedirs(SHARD_DIR, exist_ok=True)
    for n in range(SHARDS):
        mine = {c: k for c, k in codes.items() if int(c) % SHARDS == n}
        write_json(os.path.join(SHARD_DIR, f"{n}.json"), {"codes": mine, "funds": {k: funds[k] for k in set(mine.values())}},
                   ensure_ascii=False, sort_keys=True)


if __name__ == "__main__":
    main()
