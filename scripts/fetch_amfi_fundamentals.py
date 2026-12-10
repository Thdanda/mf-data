#!/usr/bin/env python3
"""Weekly job: AUM and expense ratio (TER) for every mutual fund scheme, straight from AMFI.

Writes amfi-fundamentals.json in the repo root, which the web page reads when Kuvera has no data.

  AUM  : AMFI "Average AUM - scheme wise" (quarterly, same for Regular and Direct plans)
  TER  : AMFI "TER of MF Schemes" (monthly, separate Regular and Direct values)

Schemes are keyed by a normalised name (see norm_name). The web page uses the SAME rule, so keep
the two in sync if you ever change it.
"""
import datetime as dt, json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor
import urllib.error, urllib.parse, urllib.request

BASE = "https://www.amfiindia.com"
OUT_FILE = os.environ.get("OUT_FILE", "amfi-fundamentals.json")
AUM_UNIT_DIVISOR = float(os.environ.get("AUM_UNIT_DIVISOR", "100"))   # AMFI reports rupees in lakh; /100 = crore
MAX_TER_MONTHS = int(os.environ.get("MAX_TER_MONTHS", "3"))
MAX_MF_ID = int(os.environ.get("MAX_MF_ID", "250"))   # AMC ids are small numbers (360 ONE is 62)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def get(path, params=None, referer="", tries=4):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                                               "Referer": BASE + "/" + referer})
    last = None
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except urllib.error.HTTPError as e:
            body = e.read()[:200].decode("utf-8", "ignore").replace("\n", " ")
            last = f"HTTP {e.code} {e.reason} | {body}"
            if e.code in (401, 403, 404):   # retrying will not help
                break
            time.sleep(3 * (attempt + 1))
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"{url} -> {last}")


def norm_name(n):
    """Same rule as the web page: 'DSP Large & Mid Cap Fund - Regular Plan - Growth' -> 'dsplargeandmidcap'."""
    n = str(n or "").lower().split(" - ")[0]
    n = n.replace("&amp;", "&").replace("&", " and ")
    n = re.sub(r"\([^)]*\)", " ", n)
    n = re.sub(r"\b(fund|scheme|plan|option|growth|regular|direct|idcw|dividend)\b", " ", n)
    return re.sub(r"[^a-z0-9]", "", n)


def to_num(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        s = v.replace(",", "").replace("%", "").strip()
        try:
            return float(s)
        except ValueError:
            return None
    return None


def walk(o):
    """Yield every dict found anywhere inside the JSON."""
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)


def name_key(d):
    for k in d:
        if re.search(r"scheme.*name|^schemename$|^scheme$|^name$", k, re.I) and isinstance(d[k], str) and d[k].strip():
            return k
    return None


def amc_of(d):
    for k, v in d.items():
        if re.search(r"^(mf|amc|fund ?house|mutual ?fund)(name)?$|mf_?name|amc_?name", k, re.I) and isinstance(v, str):
            return v
    return ""


def full_key(d, nk):
    key = norm_name(d[nk])
    amc = amc_of(d)
    first = re.sub(r"[^a-z0-9]", "", (amc.lower().split() or [""])[0])
    if first and not key.startswith(first):
        key = first + key
    return key



def ter_priority(field):
    """How much a TER column looks like the headline expense ratio (higher is better)."""
    f = field.lower()
    if any(w in f for w in ("brokerage", "6a", "gst", "levy", "levies", "year", "date", "code")):
        return 0
    if "total" in f or f in ("ter", "totalter"):
        return 4
    if "ter" in f and "base" not in f:
        return 3
    if "baseter" in f or "base_ter" in f:
        return 2
    if f == "ber":
        return 1
    return 0


def pick_ter(d):
    """AMFI marks Regular columns with an R_ prefix and Direct columns with D_."""
    best = {"R": None, "D": None}
    for k, v in d.items():
        m = re.match(r"^([RD])_(.+)$", k)
        x = to_num(v)
        if not m or x is None or not (0 < x < 5):
            continue
        pri = ter_priority(m.group(2))
        if pri and (best[m.group(1)] is None or pri > best[m.group(1)][0]):
            best[m.group(1)] = (pri, x, k)
    return best["R"], best["D"]


def aum_leaves(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from aum_leaves(v, f"{path}/{k}")
    elif not isinstance(o, list):
        x = to_num(o)
        if x is not None:
            yield path, x


def when(item):
    """Sort key so the newest financial year / quarter wins, whatever the ids look like."""
    text = " ".join(str(v) for v in item.values()).lower() if isinstance(item, dict) else str(item).lower()
    years = [int(y) for y in re.findall(r"20\d\d", text)]
    months = [(m.start(), i) for i, name in enumerate(MONTHS) for m in re.finditer(name[:3] + r"[a-z]*", text)]
    last_month = max(months)[1] if months else 0
    return (max(years) if years else 0, last_month)


def list_items(data):
    data = data.get("data", data) if isinstance(data, dict) else data
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return v
        return []
    return data if isinstance(data, list) else []


def parse_ter(data):
    """-> [(key, {name, regular, direct}, (reg_hit, direct_hit))] for every scheme with a usable expense ratio."""
    out = []
    for d in walk(data):
        nk = name_key(d)
        if not nk:
            continue
        reg, direct = pick_ter(d)
        if reg is None and direct is None:
            continue
        out.append((full_key(d, nk), {"name": d[nk].strip(), "regular": reg and reg[1], "direct": direct and direct[1]}, (reg, direct)))
    return out


def ter_for_month(month, ref):
    path, base = "/api/populate-te-rdata-revised", {"Month": month, "strCat": "-1", "strType": "-1"}
    recs = parse_ter(get(path, {**base, "MF_ID": "All"}, ref))
    if len(recs) >= 300:
        return recs
    # AMFI answers "All" with only the first AMC (360 ONE), so ask for each AMC one by one
    print(f"TER {month}: 'All' gave only {len(recs)} schemes; asking AMC ids 1-{MAX_MF_ID} one by one")

    def one(i):
        try:
            return parse_ter(get(path, {**base, "MF_ID": str(i)}, ref, tries=2))
        except Exception:
            return []
    with ThreadPoolExecutor(8) as pool:
        lists = list(pool.map(one, range(1, MAX_MF_ID + 1)))
    return [r for lst in lists for r in lst]


def fetch_ter():
    """Newest month first; a scheme missing from the newest month (AMCs file late) is filled from an earlier one."""
    ref = "ter-of-mf-schemes"
    today = dt.date.today()
    fy_start = today.year if today.month >= 4 else today.year - 1
    months = []
    for fy in (fy_start, fy_start - 1):
        try:
            for m in list_items(get("/api/populate-ter-month", {"year": f"{fy}-{fy + 1}"}, ref)):
                mm = re.match(r"^(\d\d)-(\d{4})$", str(m.get("MonthNumber", "")))
                if mm:
                    months.append((int(mm.group(2)), int(mm.group(1)), m["MonthNumber"]))
        except Exception as e:
            print(f"TER month list for {fy}-{fy + 1} failed: {e}")
    months = sorted(set(months), reverse=True)[:MAX_TER_MONTHS]
    merged, newest = {}, None
    for _, _, month in months:
        recs = ter_for_month(month, ref)
        added, used = 0, {}
        for key, rec, (reg, direct) in recs:
            for who, hit in (("regular", reg), ("direct", direct)):
                if hit:
                    used[who + ":" + hit[2]] = used.get(who + ":" + hit[2], 0) + 1
            if key not in merged:
                merged[key] = {**rec, "month": month}
                added += 1
        print(f"TER {month}: {len(recs)} usable schemes, {added} new; fields used: {used}")
        if recs and newest is None:
            newest = month
    return newest, merged


def fetch_aum():
    ref = "aum-data/average-aum"
    p = "/api/average-aum-schemewise"
    years = sorted(list_items(get(p, {"strType": "Categorywise"}, ref)), key=when, reverse=True)
    for fy in years[:2]:
        fy_id = fy.get("id")
        per = get(p, {"strType": "Categorywise", "fyId": fy_id}, ref)
        periods = per.get("periods") if isinstance(per, dict) and "periods" in per else list_items(per)
        for pr in sorted(periods or [], key=when, reverse=True)[:4]:
            data = get(p, {"strType": "Categorywise", "fyId": fy_id, "periodId": pr.get("id"), "MF_ID": "0"}, ref)
            out = {}
            dupes = []
            shown = False
            used = {}
            for d in walk(data):
                nk = name_key(d)
                if not nk:
                    continue
                if not shown:
                    print("AUM first record (full):", json.dumps(d)[:1800])
                    shown = True
                best = None
                for path, x in aum_leaves({k: v for k, v in d.items() if isinstance(v, dict)}):
                    if x <= 0 or "aum" not in path.lower():
                        continue
                    pl = path.lower()
                    pri = 3 if "excluding" in pl else 2 if "total" in pl else 1
                    if best is None or (pri, x) > (best[0], best[1]):
                        best = (pri, x, path)
                if best is None:
                    continue
                used[best[2]] = used.get(best[2], 0) + 1
                key, val = full_key(d, nk), round(best[1] / AUM_UNIT_DIVISOR, 2)
                if key in out:   # the same scheme listed more than once (for example one row per plan): add them up
                    dupes.append((d[nk].strip(), out[key]["aum"], val))
                    out[key]["aum"] = round(out[key]["aum"] + val, 2)
                else:
                    out[key] = {"name": d[nk].strip(), "aum": val}
            if not out:
                print(f"AUM: no usable records for fy {fy_id} period {pr}. Response starts: {json.dumps(data)[:300]}")
            if out:
                label = str(pr.get("period") or pr.get("title") or pr.get("id"))
                print(f"AUM: {len(out)} schemes for {label}; field used: {used}")
                print(f"AUM: {len(dupes)} rows shared a name with an earlier row and were added together. Examples (name, earlier, this row):", dupes[:8])
                return label, out
    return None, {}


def main():
    old = {}
    try:
        old = json.load(open(OUT_FILE, encoding="utf-8"))
    except Exception:
        pass

    ter_month = aum_period = None
    ter, aum = {}, {}
    try:
        ter_month, ter = fetch_ter()
    except Exception as e:
        print("TER failed:", e)
    try:
        aum_period, aum = fetch_aum()
    except Exception as e:
        print("AUM failed:", e)

    if not ter and not aum:
        sys.exit("Nothing came back from AMFI; keeping the previous file.")

    schemes = {}
    for key, v in ter.items():
        schemes.setdefault(key, {"name": v["name"]}).update({"ter_regular": v["regular"], "ter_direct": v["direct"], "ter_month": v["month"]})
    for key, v in aum.items():
        schemes.setdefault(key, {"name": v["name"]})["aum"] = v["aum"]

    # a part that failed today keeps its old numbers
    if not ter:
        ter_month = old.get("ter_month")
        for k, v in (old.get("schemes") or {}).items():
            if "ter_regular" in v or "ter_direct" in v:
                schemes.setdefault(k, {"name": v.get("name")}).update({x: v.get(x) for x in ("ter_regular", "ter_direct", "ter_month")})
    if not aum:
        aum_period = old.get("aum_period")
        for k, v in (old.get("schemes") or {}).items():
            if "aum" in v:
                schemes.setdefault(k, {"name": v.get("name")})["aum"] = v["aum"]

    with_ter = sum(1 for v in schemes.values() if "ter_regular" in v or "ter_direct" in v)
    print(f"{with_ter} schemes have an expense ratio")
    both = sum(1 for v in schemes.values() if "aum" in v and ("ter_regular" in v or "ter_direct" in v))
    print(f"{len(schemes)} schemes in total, {both} with both AUM and TER")
    top = sorted((v for v in schemes.values() if "aum" in v), key=lambda v: -v["aum"])[:3]
    print("Largest AUM (check these look right, in Rs crore):", [(v["name"], v["aum"]) for v in top])

    out = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "source": "AMFI",
           "ter_month": ter_month, "aum_period": aum_period, "count": len(schemes),
           "schemes": dict(sorted(schemes.items()))}
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    print("Wrote", OUT_FILE)


if __name__ == "__main__":
    main()
