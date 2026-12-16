
#!/usr/bin/env python3
"""
Daily job: build data/latest.json from Karnataka's telemetric groundwater-level data.

Source: National Water Data Portal (NWIC), dataset
  "Ground Water Telemetry Six Hourly Karnataka" (Karnataka Groundwater Department).

IMPORTANT: this script was written without being able to download the real files, so the
column detection below is a best guess. On the first run, read the log lines that start
with "COLUMNS". If a column is wrong, set the COLUMN_MAP variable (see README) and re-run.

What it does
  1. Finds the CSV files for this year and last year (CKAN API, with a hard-coded fallback).
  2. Streams them (they are large) and keeps one reading per station per day.
  3. For each station works out: latest level, change over 30 days, change over a year,
     and a data-quality flag ("stale" or "stuck").
  4. Puts each station into a taluk (by its coordinates, or by taluk name if there are none).
  5. Writes data/latest.json. If nothing usable was found, it exits with an error and does
     NOT touch the existing file, so the website keeps showing the last good data.

Levels are metres below ground level. A bigger number means the water is deeper.

Usage
  python pipeline/update_groundwater.py                 # normal run
  python pipeline/update_groundwater.py --local f.csv   # test on a CSV you already have
"""
import argparse, csv, datetime as dt, io, json, os, re, statistics, sys
from collections import defaultdict

import requests
from dateutil import parser as dtparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "latest.json")
TALUKS = os.path.join(ROOT, "data", "taluks.json")

CKAN = "https://nwdp.nwic.gov.in"
DATASET = "kwris-ground-water-telemetry-six-hourly-karnataka"
PAGE = f"{CKAN}/dataset/{DATASET}"
# Used only if the CKAN API cannot be reached. Update these if the portal adds new files.
FALLBACK_URLS = [
    ("Ground Water Telemetry Six Hourly Karnataka 2025 Part 2",
     f"{CKAN}/dataset/e67cc282-0399-49db-84af-c1416838cd5b/resource/011ee100-8310-42e4-aa2d-ad04585b1e5c/download/karnataka_tel_gw_wl_six_hourly_data_2025_2.csv"),
    ("Ground Water Telemetry Six Hourly Karnataka 2026 Part 1",
     f"{CKAN}/dataset/e67cc282-0399-49db-84af-c1416838cd5b/resource/a2540dd2-6248-4a3e-95b5-d9f76f2a8c2c/download/karnataka_tel_gw_wl_six_hourly_data_2026_1.csv"),
    ("Ground Water Telemetry Six Hourly Karnataka 2026 Part 2",
     f"{CKAN}/dataset/e67cc282-0399-49db-84af-c1416838cd5b/resource/efd53393-7adf-4471-9f8c-9b7eebe3b41d/download/karnataka_tel_gw_wl_six_hourly_data_2026_2.csv"),
]

MIN_LEVEL, MAX_LEVEL = 0.0, 300.0   # metres below ground; values outside are treated as sensor errors
STALE_DAYS = 7                      # latest reading older than this is flagged "stale"
STUCK_DAYS = 14                     # same value on all of the last N days is flagged "stuck"

def norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())

# ---------------------------------------------------------------- finding the files
def list_resources():
    try:
        r = requests.get(f"{CKAN}/api/3/action/package_show", params={"id": DATASET}, timeout=60)
        r.raise_for_status()
        res = r.json()["result"]["resources"]
        out = [(x.get("name") or "", x.get("url") or "") for x in res if (x.get("format") or "").lower() == "csv"]
        if out:
            print(f"Found {len(out)} CSV resources through the CKAN API")
            return out
    except Exception as e:
        print(f"CKAN API not usable ({e}); using the built-in list of files")
    return FALLBACK_URLS

def wanted(resources, today):
    """Keep files whose name mentions this year or last year."""
    keep = []
    for name, url in resources:
        years = [int(y) for y in re.findall(r"20\d\d", name)]
        if years and max(years) >= today.year - 1:
            keep.append((name, url))
    return keep or resources[-3:]

# ---------------------------------------------------------------- reading rows
def detect_columns(header, override):
    cols = list(header)
    def pick(patterns, exclude=()):
        for pat in patterns:
            for c in cols:
                if re.search(pat, c, re.I) and not any(re.search(e, c, re.I) for e in exclude):
                    return c
        return None
    m = {
        "time": pick([r"date.?time", r"timestamp", r"^time$", r"date"]),
        "station": pick([r"station.?(code|id)", r"well.?(code|id)", r"site.?(code|id)", r"^code$", r"^id$", r"station"], exclude=[r"name"]),
        "name": pick([r"station.?name", r"well.?name", r"site.?name", r"^name$"]),
        "lat": pick([r"^lat", r"latitude"]),
        "lon": pick([r"^lon", r"^lng", r"longitude"]),
        "district": pick([r"district"]),
        "taluk": pick([r"taluk", r"tehsil", r"block", r"mandal"]),
        "level": pick([r"water.?level", r"gwl", r"mbgl", r"depth.?to", r"level", r"depth", r"value", r"reading"],
                      exclude=[r"station", r"lat", r"lon", r"time", r"date", r"well.?depth", r"code", r"name", r"district", r"taluk"]),
    }
    m.update({k: v for k, v in (override or {}).items() if v})
    print("COLUMNS header:", cols)
    print("COLUMNS chosen:", m)
    return m

def parse_day(s, cache):
    key = s[:10]
    if key in cache:
        return cache[key]
    token = s.strip().split(" ")[0].split("T")[0]
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}$", token):
            d = dt.date.fromisoformat(token)          # exact, never day/month swapped
        else:
            d = dtparse.parse(token, dayfirst=True).date()   # Indian style dd-mm-yyyy
    except Exception:
        d = None
    cache[key] = d
    return d

def read_csv_lines(lines, override, state):
    rdr = csv.reader(lines)
    header = next(rdr)
    header = [h.strip().lstrip("\ufeff") for h in header]
    m = detect_columns(header, override)
    idx = {k: (header.index(v) if v in header else None) for k, v in m.items()}
    for need in ("time", "station", "level"):
        if idx[need] is None:
            raise SystemExit(f"Could not find the '{need}' column. Header was {header}. "
                             f"Set COLUMN_MAP, e.g. {{\"{need}\":\"<real column name>\"}}")
    cache = state["datecache"]
    n = 0
    for row in rdr:
        if len(row) < len(header):
            continue
        try:
            lvl = float(row[idx["level"]])
        except ValueError:
            continue
        if not (MIN_LEVEL <= lvl <= MAX_LEVEL):
            continue
        sid = row[idx["station"]].strip()
        tstr = row[idx["time"]].strip()
        day = parse_day(tstr, cache)
        if not sid or day is None:
            continue
        rest = tstr[11:] if len(tstr) > 10 else ""
        daily = state["daily"][sid]
        prev = daily.get(day)
        if prev is None or rest >= prev[0]:
            daily[day] = (rest, lvl)
        meta = state["meta"].setdefault(sid, {})
        for key in ("name", "lat", "lon", "district", "taluk"):
            if idx.get(key) is not None and not meta.get(key):
                meta[key] = row[idx[key]].strip()
        n += 1
    return n

def stream_url(url):
    print("Downloading", url)
    with requests.get(url, stream=True, timeout=(30, 300)) as r:
        r.raise_for_status()
        r.encoding = "utf-8-sig"
        for line in r.iter_lines(decode_unicode=True):
            if line:
                yield line

# ---------------------------------------------------------------- taluk lookup
class TalukIndex:
    def __init__(self):
        from shapely.geometry import Polygon
        from shapely.strtree import STRtree
        data = json.load(open(TALUKS, encoding="utf-8"))
        self.items, geoms = [], []
        for t in data:
            polys = []
            for ring in t["rings"]:
                try:
                    p = Polygon(ring)
                    if not p.is_valid:
                        p = p.buffer(0)
                    if not p.is_empty:
                        polys.append(p)
                except Exception:
                    pass
            for p in polys:
                self.items.append(t)
                geoms.append(p)
        self.geoms = geoms
        self.tree = STRtree(geoms)
        self.by_name = {(norm(t["district"]), norm(t["taluk"])): t["code"] for t in data}
        self.by_taluk = defaultdict(list)
        for t in data:
            self.by_taluk[norm(t["taluk"])].append(t)

    def locate(self, lat, lon, district, taluk):
        from shapely.geometry import Point
        try:
            la, lo = float(lat), float(lon)
            pt = Point(lo, la)
            for i in self.tree.query(pt):
                if self.geoms[i].contains(pt):
                    t = self.items[i]
                    return t["code"], t["district"]
        except (TypeError, ValueError):
            pass
        if taluk:
            c = self.by_name.get((norm(district), norm(taluk)))
            if c:
                return c, district
            hits = self.by_taluk.get(norm(taluk), [])
            if len(hits) == 1:
                return hits[0]["code"], hits[0]["district"]
        return "", district or ""

# ---------------------------------------------------------------- summaries
def nearest(days, target, tol):
    best = None
    for d in days:
        gap = abs((d - target).days)
        if gap <= tol and (best is None or gap < best[0]):
            best = (gap, d)
    return best[1] if best else None

def summarise(state, today, idx):
    stations = []
    for sid, daily in state["daily"].items():
        days = sorted(daily)
        if not days:
            continue
        last = days[-1]
        level = daily[last][1]
        d30 = nearest(days, last - dt.timedelta(days=30), 3)
        d365 = nearest(days, last - dt.timedelta(days=365), 10)
        flag = ""
        if (today - last).days > STALE_DAYS:
            flag = "stale"
        else:
            tail = [daily[d][1] for d in days[-STUCK_DAYS:]]
            if len(tail) >= STUCK_DAYS and len(set(tail)) == 1:
                flag = "stuck"
        meta = state["meta"].get(sid, {})
        tc, dist = idx.locate(meta.get("lat"), meta.get("lon"), meta.get("district"), meta.get("taluk"))
        rec = {
            "id": sid,
            "n": meta.get("name") or sid,
            "d": dist,
            "tc": tc,
            "v": round(level, 2),
            "t": last.isoformat(),
        }
        try:
            rec["lat"], rec["lon"] = round(float(meta["lat"]), 4), round(float(meta["lon"]), 4)
        except (KeyError, TypeError, ValueError):
            pass
        if d30:
            rec["c30"] = round(level - daily[d30][1], 2)
        if d365:
            rec["c1y"] = round(level - daily[d365][1], 2)
        if flag:
            rec["f"] = flag
        stations.append(rec)
    stations.sort(key=lambda s: (s["d"], s["tc"], s["n"]))

    taluks = {}
    by_t = defaultdict(list)
    for s in stations:
        if s["tc"]:
            by_t[s["tc"]].append(s)
    for tc, rows in by_t.items():
        ok = [r for r in rows if not r.get("f")]
        use = ok or rows
        ch = [r["c1y"] for r in use if "c1y" in r]
        taluks[tc] = {
            "n": len(rows),
            "ok": len(ok),
            "median": round(statistics.median(r["v"] for r in use), 1),
            "min": round(min(r["v"] for r in use), 1),
            "max": round(max(r["v"] for r in use), 1),
            "c1y": round(statistics.median(ch), 1) if ch else None,
            "t": max(r["t"] for r in rows),
            "basis": "working stations" if ok else "all stations (none passed the quality check)",
        }
    return stations, taluks

# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="append", help="read this CSV file instead of downloading (can repeat)")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()

    override = {}
    if os.environ.get("COLUMN_MAP"):
        override = json.loads(os.environ["COLUMN_MAP"])
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    state = {"daily": defaultdict(dict), "meta": {}, "datecache": {}}
    used = []

    if args.local:
        for path in args.local:
            with open(path, encoding="utf-8-sig", newline="") as f:
                n = read_csv_lines(f, override, state)
            print(f"{path}: {n} usable rows")
            used.append(os.path.basename(path))
    else:
        for name, url in wanted(list_resources(), today):
            n = read_csv_lines(stream_url(url), override, state)
            print(f"{name}: {n} usable rows")
            used.append(name)

    if not state["daily"]:
        sys.exit("No usable readings were found. Not changing data/latest.json.")

    idx = TalukIndex()
    stations, taluks = summarise(state, today, idx)
    unplaced = sum(1 for s in stations if not s["tc"])
    last_read = max(s["t"] for s in stations)
    print(f"{len(stations)} stations, {len(taluks)} taluks with stations, {unplaced} stations not placed in a taluk")
    print("COLUMNS check: latest reading date =", last_read)

    out = {
        "generated": now.replace(microsecond=0, tzinfo=None).isoformat() + "Z",
        "source": {
            "name": "National Water Data Portal (NWIC), Karnataka Groundwater Department telemetry, six hourly",
            "url": PAGE,
            "files": used,
            "last_reading": last_read,
            "note": "Levels are metres below ground level. A larger number means deeper water. c30 and c1y are the change over 30 days and one year; positive means the water got deeper.",
        },
        "stations": stations,
        "taluks": taluks,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(tmp, args.out)
    print("Wrote", args.out)

if __name__ == "__main__":
    main()

