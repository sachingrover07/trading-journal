"""Builds the free end-of-day stock screener data for the Trading Journal app.

Runs every weekday evening on GitHub Actions (see .github/workflows/screener-data.yml).
Source: NSE's public daily "bhavcopy" files (sec_bhavdata_full). Data is end of day, not live.

Usage:  python screener_data.py <data_folder>
The folder keeps hist.json.gz (about one year of prices) and gets screener.json (what the app reads).
Only the Python standard library is used.
"""
import csv, datetime as dt, gzip, io, json, os, sys, time, urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
BHAV = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{}.csv"
NAMES = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
INDEX = "https://nsearchives.nseindia.com/content/indices/{}.csv"
KEEP = 260            # trading days kept (about one year)
BACKFILL_DAYS = 380   # calendar days to look back when there is no history yet


def get(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.nseindia.com/", "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None          # holiday or file not out yet
            time.sleep(2 + 3 * i)
        except Exception:
            time.sleep(2 + 3 * i)
    raise RuntimeError("could not download " + url)


def num(x):
    x = (x or "").strip()
    try:
        return float(x)
    except ValueError:
        return None


def read_bhav(text):
    """EQ series rows: symbol -> [close, high, low, volume, delivery %, prev close, open]."""
    out = {}
    rows = csv.reader(io.StringIO(text))
    head = [h.strip() for h in next(rows)]
    ix = {h: i for i, h in enumerate(head)}
    for r in rows:
        if len(r) < len(head) or r[ix["SERIES"]].strip() != "EQ":
            continue
        c = num(r[ix["CLOSE_PRICE"]])
        if not c:
            continue
        out[r[ix["SYMBOL"]].strip()] = [c, num(r[ix["HIGH_PRICE"]]), num(r[ix["LOW_PRICE"]]),
                                        num(r[ix["TTL_TRD_QNTY"]]) or 0, num(r[ix["DELIV_PER"]]),
                                        num(r[ix["PREV_CLOSE"]]), num(r[ix["OPEN_PRICE"]])]
    return out


def file_date(text):
    """The trading date written inside the file (DATE1 column), or None if it cannot be read."""
    rows = csv.reader(io.StringIO(text))
    head = [h.strip() for h in next(rows)]
    if "DATE1" not in head:
        return None
    i = head.index("DATE1")
    for r in rows:
        if len(r) >= len(head):
            try:
                return dt.datetime.strptime(r[i].strip(), "%d-%b-%Y").date()
            except ValueError:
                return None
    return None


def is_repeat(day, prev):
    """True if over 90% of the stocks have exactly the same prices, volume and delivery as the day before."""
    common = [s for s in day if s in prev]
    return bool(common) and sum(day[s][:5] == prev[s][:5] for s in common) > 0.9 * len(common)


def drop_repeats(h):
    """Remove market holidays that were stored earlier as a copy of the previous trading day."""
    dates, days, dropped = [], [], []
    for d, day in zip(h["dates"], h["days"]):
        if days and is_repeat(day, days[-1]):
            dropped.append(d)
        else:
            dates.append(d); days.append(day)
    h["dates"], h["days"] = dates, days
    if dropped:
        print(f"removed {len(dropped)} repeated day(s) from the history: {', '.join(dropped)}")


def load_hist(folder):
    p = os.path.join(folder, "hist.json.gz")
    if not os.path.exists(p):
        return {"dates": [], "days": []}
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def save_hist(folder, h):
    with gzip.open(os.path.join(folder, "hist.json.gz"), "wt", encoding="utf-8") as f:
        json.dump(h, f, separators=(",", ":"))


def update_hist(h):
    """Add every trading day after the last one we have, up to today (IST)."""
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).date()
    drop_repeats(h)
    # NSE sometimes puts out an incomplete file first. If the last stored day is much smaller
    # than the day before it, drop it so it is downloaded again.
    if len(h["days"]) >= 2 and len(h["days"][-1]) < 0.9 * len(h["days"][-2]):
        print(f"dropping incomplete day {h['dates'][-1]} ({len(h['days'][-1])} stocks)")
        h["dates"].pop(); h["days"].pop()
        h["last_full"] = {s: v + [None, None] for s, v in h["days"][-1].items()}
    last = dt.date.fromisoformat(h["dates"][-1]) if h["dates"] else today - dt.timedelta(days=BACKFILL_DAYS)
    d, added = last + dt.timedelta(days=1), 0
    while d <= today:
        if d.weekday() < 5:
            text = get(BHAV.format(d.strftime("%d%m%Y")))
            if text and "SYMBOL" in text[:200]:
                # On a market holiday NSE serves the previous trading day's file under the holiday's name.
                inside = file_date(text)
                day = read_bhav(text)
                if (inside and inside != d) or (h["days"] and is_repeat(day, h["days"][-1])):
                    print(f"skipping {d}: the file holds data of {inside or 'the previous day'} (market holiday)")
                    time.sleep(0.4)
                    d += dt.timedelta(days=1)
                    continue
                if len(day) < 0.9 * (len(h["days"][-1]) if h["days"] else 0):
                    print(f"skipping incomplete file for {d} ({len(day)} stocks); will try again on the next run")
                    break
                if len(day) > 500:
                    h["dates"].append(d.isoformat())
                    # keep only what the indicators need: close, high, low, volume, delivery %
                    h["days"].append({s: v[:5] for s, v in day.items()})
                    h.setdefault("last_full", {})
                    h["last_full"] = day
                    added += 1
            time.sleep(0.4)
        d += dt.timedelta(days=1)
    h["dates"], h["days"] = h["dates"][-KEEP:], h["days"][-KEEP:]
    return added


def sma(a, n):
    return sum(a[-n:]) / n if len(a) >= n else None


def rsi(closes, n=14):
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        ch = closes[i] - closes[i - 1]
        gains += max(ch, 0); losses += max(-ch, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        ch = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(ch, 0)) / n
        al = (al * (n - 1) + max(-ch, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def atr(hs, ls, cs, n=14):
    if len(cs) <= n:
        return None
    trs = [max(hs[i] - ls[i], abs(hs[i] - cs[i - 1]), abs(ls[i] - cs[i - 1])) for i in range(1, len(cs))]
    a = sum(trs[:n]) / n
    for t in trs[n:]:
        a = (a * (n - 1) + t) / n
    return a


def index_set(name):
    text = get(INDEX.format(name))
    if not text:
        return set()
    return {r["Symbol"].strip() for r in csv.DictReader(io.StringIO(text)) if r.get("Symbol")}


def build(h):
    names = {}
    t = get(NAMES)
    if t:
        for r in csv.reader(io.StringIO(t)):
            if len(r) > 1 and r[0] != "SYMBOL":
                names[r[0].strip()] = r[1].strip()
    n50, n500 = index_set("ind_nifty50list"), index_set("ind_nifty500list")
    today = h.get("last_full", {})
    rows = []
    for s, v in today.items():
        series = [d[s] for d in h["days"] if s in d]
        if len(series) < 25:
            continue
        cs = [x[0] for x in series]; hs = [x[1] or x[0] for x in series]; ls = [x[2] or x[0] for x in series]
        vs = [x[3] for x in series]
        c, prev, opn = v[0], v[5] or cs[-2], v[6]
        avgv20 = sum(vs[-21:-1]) / 20 if len(vs) >= 21 else None
        if c < 5 or not avgv20 or avgv20 < 5000:
            continue                                    # skip tiny or illiquid stocks
        hi52, lo52 = max(hs[-250:]), min(ls[-250:])
        hi20 = max(hs[-21:-1])
        d20, d50, d200 = sma(cs, 20), sma(cs, 50), sma(cs, 200)
        r = rsi(cs[-120:])
        a = atr(hs[-60:], ls[-60:], cs[-60:])
        def pct(n):
            return round((c / cs[-1 - n] - 1) * 100, 2) if len(cs) > n else None
        rows.append([
            s, names.get(s, ""), 2 if s in n50 else 1 if s in n500 else 0,
            round(c, 2), round((c / prev - 1) * 100, 2) if prev else None,
            int(v[3]), round(v[3] / avgv20, 2), v[4],
            round(hi52, 2), round(lo52, 2), round((c / hi52 - 1) * 100, 2), round((c / lo52 - 1) * 100, 2),
            round(d20, 2) if d20 else None, round(d50, 2) if d50 else None, round(d200, 2) if d200 else None,
            round(r, 1) if r is not None else None, round(a, 2) if a else None,
            pct(5), pct(21), 1 if v[1] and v[1] > hi20 and c > hi20 else 0,
            round((opn / prev - 1) * 100, 2) if opn and prev else None,
            round(v[1], 2) if v[1] else None, round(v[2], 2) if v[2] else None,
        ])
    rows.sort(key=lambda x: (-x[2], x[0]))
    return {
        "asof": h["dates"][-1], "source": "NSE end-of-day bhavcopy. Not live. For education only.",
        "cols": ["sym", "name", "idx", "close", "chg", "vol", "volx", "deliv", "hi52", "lo52", "from_hi", "from_lo",
                 "dma20", "dma50", "dma200", "rsi", "atr", "w1", "m1", "brk20", "gap", "high", "low"],
        "rows": rows,
    }


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(folder, exist_ok=True)
    h = load_hist(folder)
    added = update_hist(h)
    print(f"added {added} day(s); history {len(h['dates'])} days up to {h['dates'][-1] if h['dates'] else '-'}")
    if not h["dates"]:
        raise SystemExit("no data")
    save_hist(folder, h)
    data = build(h)
    with open(os.path.join(folder, "screener.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"), ensure_ascii=False)
    print(f"screener rows: {len(data['rows'])}")


if __name__ == "__main__":
    main()
