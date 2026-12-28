"""Daily updater for the Niseko area snow tracker.

Adds the latest complete days to data.json from the Japan Meteorological Agency:
  - Kutchan (JMA station 47433): daily values + hourly wind for direction
  - Kimobetsu (JMA AMeDAS 喜茂別, 0060 / 16286, 263 m): daily values incl. snow
    (stored in the mk_* columns, which hold the second station)

Run by .github/workflows/update.yml every morning (Japan time).
Safety: before writing, it re-reads days that are already in data.json and
checks that the numbers it parses match what is stored. If they don't, the
page layout has probably changed, so it stops without saving anything.
"""
import datetime as dt
import html
import json
import math
import re
import sys
import time
import urllib.request

JST = dt.timezone(dt.timedelta(hours=9))
UA = "Mozilla/5.0 (niseko-snow-tracker; daily, low-volume)"
DATA = "data.json"

D16 = ["北", "北北東", "北東", "東北東", "東", "東南東", "南東", "南南東",
       "南", "南南西", "南西", "西南西", "西", "西北西", "北西", "北北西"]

KUTCHAN_DAILY = "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=16&block_no=47433&year={y}&month={m}&day=&view="
KUTCHAN_HOURLY = "https://www.data.jma.go.jp/stats/etrn/view/hourly_s1.php?prec_no=16&block_no=47433&year={y}&month={m}&day={d}&view="
MAKKARI_DAILY = "https://www.data.jma.go.jp/stats/etrn/view/daily_a1.php?prec_no=16&block_no=0060&year={y}&month={m}&day=&view="  # Kimobetsu

# Column positions in JMA tables (0 = the day / hour column).
KD = dict(prcp=3, tavg=6, tmax=7, tmin=8, wind=11, gust=14, snow=17, depth=18)   # daily_s1
MD = dict(prcp=1, tavg=4, tmax=5, tmin=6, wind=9, gust=12, wdir=14, snow=16, depth=17)  # daily_a1 (Kimobetsu)
KH = dict(speed=8, wdir=9)                                              # hourly_s1


def fetch(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:  # network hiccup: wait and retry
            last = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"Could not fetch {url}: {last}")


def table_rows(page, table_id="tablefix1"):
    """Return the data rows (lists of cell text) of a JMA table."""
    m = re.search(r'<table[^>]*id=["\']%s["\'][^>]*>(.*?)</table>' % table_id, page, re.S)
    if not m:
        raise RuntimeError("JMA table not found - page layout may have changed")
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S):
        if "<th" in tr:
            continue
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if cells and cells[0].isdigit():
            rows.append(cells)
    return rows


def num(cell, zero_if_none_phenomenon=False):
    """Parse a JMA cell. '--' = no phenomenon, ')' = usable, ']' / '///' / '×' = unusable."""
    c = (cell or "").replace("　", " ").strip()
    if c in ("--", "－－") and zero_if_none_phenomenon:
        return 0.0
    if not c or "]" in c or "///" in c or "×" in c or "#" in c or c == "--":
        return None
    c = c.replace(")", "").strip()
    try:
        return float(c)
    except ValueError:
        return None


def direction(cell):
    c = (cell or "").replace(")", "").strip()
    return D16.index(c) * 22.5 if c in D16 else None


def r1(x):
    return None if x is None else round(x, 1)


def kutchan_daily(y, m):
    out = {}
    for c in table_rows(fetch(KUTCHAN_DAILY.format(y=y, m=m))):
        d = dt.date(y, m, int(c[0])).isoformat()
        if len(c) <= KD["depth"]:
            continue
        w, g = num(c[KD["wind"]]), num(c[KD["gust"]])
        out[d] = dict(
            kutchan_prcp_mm=num(c[KD["prcp"]], True),
            tavg_c=num(c[KD["tavg"]]), tmax_c=num(c[KD["tmax"]]), tmin_c=num(c[KD["tmin"]]),
            wind_kmh=r1(w * 3.6) if w is not None else None,
            gust_kmh=r1(g * 3.6) if g is not None else None,
            kutchan_snow_cm=num(c[KD["snow"]], True),
            kutchan_depth_cm=num(c[KD["depth"]], True),
            _wind_ms=w,
        )
    return out


def makkari_daily(y, m):
    out = {}
    for c in table_rows(fetch(MAKKARI_DAILY.format(y=y, m=m))):
        d = dt.date(y, m, int(c[0])).isoformat()
        if len(c) <= MD["depth"]:
            continue
        w, g = num(c[MD["wind"]]), num(c[MD["gust"]])
        out[d] = dict(
            mk_prcp_mm=num(c[MD["prcp"]], True),
            mk_tavg_c=num(c[MD["tavg"]]), mk_tmax_c=num(c[MD["tmax"]]), mk_tmin_c=num(c[MD["tmin"]]),
            mk_wind_kmh=r1(w * 3.6) if w is not None else None,
            mk_gust_kmh=r1(g * 3.6) if g is not None else None,
            mk_wdir_deg=direction(c[MD["wdir"]]),
            mk_snow_cm=num(c[MD["snow"]], True),
            mk_depth_cm=num(c[MD["depth"]], True),
        )
    return out


def kutchan_wind_direction(date, daily_mean_ms):
    """Speed-weighted mean direction from the 24 hourly readings."""
    rows = table_rows(fetch(KUTCHAN_HOURLY.format(y=date.year, m=date.month, d=date.day)))
    u = v = tot = 0.0
    speeds = []
    for c in rows:
        if len(c) <= KH["wdir"]:
            continue
        s = num(c[KH["speed"]])
        if s is None:
            continue
        speeds.append(s)
        a = direction(c[KH["wdir"]])
        if a is None:  # calm or missing
            continue
        u += s * math.sin(math.radians(a))
        v += s * math.cos(math.radians(a))
        tot += s
    if len(speeds) < 20 or tot == 0:
        return None
    if daily_mean_ms is not None and abs(sum(speeds) / len(speeds) - daily_mean_ms) > 0.6:
        raise RuntimeError(f"Hourly wind for {date} doesn't match the daily mean - layout may have changed")
    return round((math.degrees(math.atan2(u, v)) + 360) % 360)


def close(a, b, tol=0.15):
    return a is None or b is None or abs(a - b) <= tol


def main():
    data = json.load(open(DATA, encoding="utf-8"))
    rows = data["rows"]
    by_date = {r["date"]: r for r in rows}
    cols = list(rows[0].keys())

    today = dt.datetime.now(JST).date()
    yesterday = today - dt.timedelta(days=1)
    last = dt.date.fromisoformat(rows[-1]["date"])
    start = last - dt.timedelta(days=2)  # re-check the last 3 days too
    days = [start + dt.timedelta(days=i) for i in range((yesterday - start).days + 1)]
    if not days:
        print("Nothing to do.")
        return

    months = sorted({(d.year, d.month) for d in days})
    kd, md = {}, {}
    for y, m in months:
        kd.update(kutchan_daily(y, m))
        md.update(makkari_daily(y, m))

    # Safety check: parsed values for stored days should match what we have. JMA sometimes revises a value after
    # first publishing it (e.g. precipitation 0.5 -> 1.0 mm), so one or two differences are taken as revisions and
    # stored; more than that across the re-checked days means the page layout has probably changed, so stop.
    mismatches = []
    for d in days:
        k = d.isoformat()
        if k in by_date and k in kd:
            for f in ("kutchan_prcp_mm", "tavg_c", "tmin_c", "kutchan_depth_cm"):
                if not close(by_date[k].get(f), kd[k].get(f)):
                    mismatches.append((k, f, by_date[k].get(f), kd[k].get(f)))
        if k in by_date and k in md:
            for f in ("mk_prcp_mm", "mk_tavg_c", "mk_depth_cm"):
                if not close(by_date[k].get(f), md[k].get(f)):
                    mismatches.append((k, f, by_date[k].get(f), md[k].get(f)))
    if len(mismatches) > 2:
        sys.exit("STOP: " + "; ".join(f"{k} {f} parsed {n} but stored {o}" for k, f, o, n in mismatches)
                 + " - JMA layout may have changed")
    revised = []
    for k, f, o, n in mismatches:
        by_date[k][f] = float(n)
        revised.append(k)
        print(f"{k}: JMA revised {f} from {o} to {n} - stored the revised value")

    changed = list(dict.fromkeys(revised))
    for d in days:
        k = d.isoformat()
        kk, mm = kd.get(k), md.get(k)
        if k not in by_date:
            if not kk or kk.get("tavg_c") is None:
                print(f"{k}: JMA daily values not published yet - skipped.")
                break  # keep dates contiguous
            row = {c: None for c in cols}
            row["date"] = k
            rows.append(row)
            by_date[k] = row
        row = by_date[k]
        before = dict(row)
        new = {}
        if kk:
            new.update({c: v for c, v in kk.items() if not c.startswith("_")})
            if row.get("wdir_deg") is None and kk.get("_wind_ms") is not None:
                try:
                    new["wdir_deg"] = kutchan_wind_direction(d, kk["_wind_ms"])
                except RuntimeError as e:
                    sys.exit(f"STOP: {e}")
        if mm:
            new.update(mm)
        for c, v in new.items():
            if c in row and row[c] is None and v is not None:  # only fill blanks
                row[c] = float(v)
        if row != before and k not in changed:
            changed.append(k)

    if not changed:
        print("No new data.")
        return
    rows.sort(key=lambda r: r["date"])
    data["updated"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    for k in changed:
        r = by_date[k]
        print(f"{k}: Kutchan snow {r['kutchan_snow_cm']} cm, depth {r['kutchan_depth_cm']} cm, "
              f"precip {r['kutchan_prcp_mm']} mm, {r['tavg_c']} °C | Makkari {r['mk_prcp_mm']} mm, {r['mk_tavg_c']} °C")


if __name__ == "__main__":
    main()
