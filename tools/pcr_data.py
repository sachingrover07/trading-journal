"""Builds the free end-of-day Put Call Ratio (PCR) data for the Trading Journal app.

Runs every weekday evening on GitHub Actions, after the screener (see .github/workflows/screener-data.yml).
Source: NSE's public daily F&O "bhavcopy" file (UDiFF format). Data is end of day, not live.

Usage:  python pcr_data.py <data_folder>
The folder keeps pcr.json: the latest day in detail plus a short daily history for each index.
Only the Python standard library is used.
"""
import csv, datetime as dt, io, json, os, sys, time, urllib.error, urllib.request, zipfile

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
FO = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{}_F_0000.csv.zip"
INDICES = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"]
KEEP = 120            # trading days of PCR history kept per index
BACKFILL_DAYS = 70    # calendar days to look back when there is no history yet
AROUND = 12           # strikes shown on each side of the at-the-money strike


def get_bytes(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.nseindia.com/", "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None          # holiday or file not out yet
            time.sleep(2 + 3 * i)
        except Exception:
            time.sleep(2 + 3 * i)
    raise RuntimeError("could not download " + url)


def num(x):
    try:
        return float((x or "").strip())
    except ValueError:
        return 0.0


def read_fo(raw):
    """Index option rows: {index: {expiry: {strike: [ce_oi, pe_oi, ce_chg, pe_chg]}}, plus spot per index."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        text = z.read(name).decode("utf-8", "replace")
    rows = csv.reader(io.StringIO(text))
    head = [h.strip() for h in next(rows)]
    ix = {h: i for i, h in enumerate(head)}
    need = ["FinInstrmTp", "TckrSymb", "XpryDt", "StrkPric", "OptnTp", "OpnIntrst", "ChngInOpnIntrst", "UndrlygPric"]
    missing = [k for k in need if k not in ix]
    if missing:
        raise SystemExit(f"F&O file format changed, missing {missing}; header: {head}")
    data, spot = {}, {}
    for r in rows:
        if len(r) < len(head) or r[ix["FinInstrmTp"]].strip() != "IDO":
            continue
        sym = r[ix["TckrSymb"]].strip()
        if sym not in INDICES:
            continue
        side = r[ix["OptnTp"]].strip().upper()
        if side not in ("CE", "PE"):
            continue
        exp, k = r[ix["XpryDt"]].strip()[:10], num(r[ix["StrkPric"]])
        k = int(k) if k == int(k) else k
        cell = data.setdefault(sym, {}).setdefault(exp, {}).setdefault(k, [0, 0, 0, 0])
        j = 0 if side == "CE" else 1
        cell[j] += int(num(r[ix["OpnIntrst"]]))
        cell[j + 2] += int(num(r[ix["ChngInOpnIntrst"]]))
        u = num(r[ix["UndrlygPric"]])
        if u:
            spot[sym] = u
    return data, spot


def summary(chain, spot):
    """chain: {expiry: {strike: [ce, pe, ce_chg, pe_chg]}} for one index on one day."""
    exps = sorted(chain)
    ce = sum(v[0] for e in exps for v in chain[e].values())
    pe = sum(v[1] for e in exps for v in chain[e].values())
    near = exps[0]
    nc = chain[near]
    nce, npe = sum(v[0] for v in nc.values()), sum(v[1] for v in nc.values())
    return {
        "pcr": round(pe / ce, 3) if ce else None,
        "pcr_near": round(npe / nce, 3) if nce else None,
        "ce_oi": ce, "pe_oi": pe,
        "ce_chg": sum(v[2] for e in exps for v in chain[e].values()),
        "pe_chg": sum(v[3] for e in exps for v in chain[e].values()),
        "spot": round(spot, 2) if spot else None,
        "near": near,
    }


def detail(chain, spot):
    """Strike-wise OI for the nearest expiry, around the at-the-money strike, plus max pain."""
    near = sorted(chain)[0]
    nc = chain[near]
    ks = sorted(nc)
    if not ks:
        return {}
    steps = sorted({round(b - a, 2) for a, b in zip(ks, ks[1:]) if b > a})
    step = steps[0] if steps else None
    atm = min(ks, key=lambda k: abs(k - spot)) if spot else ks[len(ks) // 2]
    i = ks.index(atm)
    show = ks[max(0, i - AROUND): i + AROUND + 1]
    pain = {K: sum(v[0] * max(0, K - s) + v[1] * max(0, s - K) for s, v in nc.items()) for K in ks}
    max_ce = max(nc.items(), key=lambda kv: kv[1][0])
    max_pe = max(nc.items(), key=lambda kv: kv[1][1])
    return {
        "expiry": near, "atm": atm, "step": step,
        "max_pain": min(pain, key=pain.get),
        "max_ce": [max_ce[0], max_ce[1][0]], "max_pe": [max_pe[0], max_pe[1][1]],
        "strikes": [[k] + nc[k] for k in show],   # [strike, ce_oi, pe_oi, ce_chg, pe_chg]
    }


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "pcr.json")
    old = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                old = json.load(f)
        except Exception:
            old = {}
    hist = {s: (old.get("idx", {}).get(s, {}).get("hist") or []) for s in INDICES}
    latest = {s: old["idx"][s] for s in INDICES if s in old.get("idx", {})}
    have = {h[0] for s in INDICES for h in hist[s]}
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).date()
    last = dt.date.fromisoformat(old["asof"]) if old.get("asof") else today - dt.timedelta(days=BACKFILL_DAYS)
    d, added, asof = last + dt.timedelta(days=1), 0, old.get("asof")
    while d <= today:
        if d.weekday() < 5 and d.isoformat() not in have:
            raw = get_bytes(FO.format(d.strftime("%Y%m%d")))
            if raw:
                data, spot = read_fo(raw)
                if data:
                    for s in INDICES:
                        if s not in data:
                            continue
                        sm = summary(data[s], spot.get(s))
                        hist[s].append([d.isoformat(), sm["pcr"], sm["pcr_near"], sm["spot"], sm["ce_oi"], sm["pe_oi"]])
                        latest[s] = dict(sm, **detail(data[s], spot.get(s)))
                    asof, added = d.isoformat(), added + 1
            time.sleep(0.5)
        d += dt.timedelta(days=1)
    if not asof:
        raise SystemExit("no PCR data")
    out = {"asof": asof, "source": "NSE end-of-day F&O bhavcopy. Not live. For education only.",
           "hist_cols": ["date", "pcr", "pcr_near", "spot", "ce_oi", "pe_oi"], "idx": {}}
    for s in INDICES:
        if s in latest:
            out["idx"][s] = dict(latest[s], hist=sorted(hist[s])[-KEEP:])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    print(f"PCR: added {added} day(s), as of {asof}; " + ", ".join(f"{s} {out['idx'][s]['pcr']}" for s in out["idx"]))


if __name__ == "__main__":
    main()
