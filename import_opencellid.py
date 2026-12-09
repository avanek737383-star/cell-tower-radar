#!/usr/bin/env python3
"""
OpenCellID bulk importer for CellRadar (Phase 2, Dec 2026).

Downloads per-MCC OpenCellID exports (US: MCC 310/311/312, Canada: MCC 302)
or imports local CSV / CSV.GZ files into the `cells` table of cell_towers.db.
Import is streaming (constant memory per file via a staging table) and
idempotent: cells are deduped on (radio, mcc, net, area, cell_id), keeping
the row with the most measurement samples.

A free OpenCellID API token is REQUIRED for downloads. Get one:
  1. Register at https://opencellid.org
  2. Open the dashboard -> "API Access Tokens" -> "Show Token" (looks like pk.xxxx)
  3. Run:  OPENCELLID_TOKEN=pk.xxxx python3 import_opencellid.py
Download endpoint: https://opencellid.org/ocid/downloads?token=TOKEN&type=mcc&file={MCC}.csv.gz
Notes: max 2 downloads per file per day; a per-MCC file may be generated on
first request (the endpoint returns a notice instead of data) — just re-run
after about an hour. OpenCellID data is (c) OpenCellID contributors, CC BY-SA 4.0.

Usage:
  OPENCELLID_TOKEN=pk.xxxx python3 import_opencellid.py [--mcc 310,311,312,302]
  python3 import_opencellid.py --file 310.csv.gz [--file 302.csv.gz] [--db PATH]
"""

import argparse
import csv
import gzip
import io
import os
import sqlite3
import sys
import urllib.request
import urllib.error
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB = BASE_DIR / "cell_towers.db"
DOWNLOAD_DIR = BASE_DIR / "opencellid-data"
WANTED_RADIOS = {"LTE", "NR", "UMTS", "GSM", "CDMA"}
DEFAULT_MCCS = [310, 311, 312, 302]

CELLS_DDL = """
CREATE TABLE IF NOT EXISTS cells (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    radio TEXT NOT NULL,
    mcc INTEGER NOT NULL,
    net INTEGER,
    area INTEGER,
    cell_id INTEGER NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    range_m INTEGER DEFAULT 0,
    samples INTEGER DEFAULT 0,
    avg_signal REAL,
    source TEXT NOT NULL DEFAULT 'opencellid',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(radio, mcc, net, area, cell_id)
)
"""

STAGING_DDL = """
CREATE TEMP TABLE cells_staging (
    radio TEXT, mcc INTEGER, net INTEGER, area INTEGER, cell_id INTEGER,
    lat REAL, lon REAL, range_m INTEGER, samples INTEGER, avg_signal REAL
)
"""

# SQLite bare-column + MAX() quirk: with a single MAX() aggregate, the bare
# columns come from the row holding the max — exactly the dedupe we want.
MERGE_SQL = """
INSERT INTO cells (radio, mcc, net, area, cell_id, lat, lon, range_m, samples, avg_signal)
SELECT radio, mcc, net, area, cell_id, lat, lon, range_m, MAX(samples), avg_signal
FROM cells_staging
GROUP BY radio, mcc, net, area, cell_id
ON CONFLICT(radio, mcc, net, area, cell_id) DO UPDATE SET
    lat = excluded.lat, lon = excluded.lon,
    range_m = excluded.range_m, samples = excluded.samples,
    avg_signal = excluded.avg_signal
WHERE excluded.samples > cells.samples
"""


def ensure_schema(conn):
    conn.execute(CELLS_DDL)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cells_lat ON cells(lat)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cells_lon ON cells(lon)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cells_mcc_net ON cells(mcc, net)")
    conn.commit()


def open_maybe_gzip(path):
    raw = open(path, "rb")
    magic = raw.read(2)
    raw.seek(0)
    if magic == b"\x1f\x8b":
        return io.TextIOWrapper(gzip.GzipFile(fileobj=raw), encoding="utf-8", errors="replace", newline="")
    return io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")


def import_file(conn, path, wanted_mccs):
    """Stream one OpenCellID CSV(.gz) into staging, then merge-dedupe into cells."""
    conn.execute("DROP TABLE IF EXISTS cells_staging")
    conn.execute(STAGING_DDL)
    seen = kept = 0
    batch = []
    with open_maybe_gzip(path) as fh:
        reader = csv.reader(fh)
        for row in reader:
            if not row or row[0] == "radio" or len(row) < 10:
                continue
            seen += 1
            try:
                radio = row[0].strip().upper()
                mcc = int(row[1])
                net = int(row[2]) if row[2] not in ("", None) else None
                area = int(row[3]) if row[3] not in ("", None) else None
                cell_id = int(row[4])
                lon = float(row[6])
                lat = float(row[7])
                range_m = int(float(row[8])) if row[8] else 0
                samples = int(row[9]) if row[9] else 0
                avg_signal = float(row[13]) if len(row) > 13 and row[13] else None
            except (ValueError, IndexError):
                continue
            if radio not in WANTED_RADIOS or mcc not in wanted_mccs:
                continue
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) or (lat == 0.0 and lon == 0.0):
                continue
            batch.append((radio, mcc, net, area, cell_id, lat, lon, range_m, samples, avg_signal))
            kept += 1
            if len(batch) >= 5000:
                conn.executemany("INSERT INTO cells_staging VALUES (?,?,?,?,?,?,?,?,?,?)", batch)
                batch = []
    if batch:
        conn.executemany("INSERT INTO cells_staging VALUES (?,?,?,?,?,?,?,?,?,?)", batch)
    before = conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]
    conn.execute(MERGE_SQL)
    conn.commit()
    after = conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]
    conn.execute("DROP TABLE IF EXISTS cells_staging")
    conn.commit()
    print(f"  {path}: {seen} rows scanned, {kept} in scope, cells table {before} -> {after}")
    return kept


def download_mcc(token, mcc, dest_dir):
    url = f"https://opencellid.org/ocid/downloads?token={token}&type=mcc&file={mcc}.csv.gz"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{mcc}.csv.gz"
    print(f"Downloading MCC {mcc} -> {dest}")
    req = urllib.request.Request(url, headers={"User-Agent": "CellRadarImporter/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
    except urllib.error.HTTPError as e:
        print(f"  HTTP {e.code} for MCC {mcc}: {e.reason}")
        dest.unlink(missing_ok=True)
        return None
    except Exception as e:
        print(f"  Download failed for MCC {mcc}: {e}")
        dest.unlink(missing_ok=True)
        return None
    # OpenCellID answers with a small text/HTML notice while the file is being
    # generated; a real export is gzip data.
    with open(dest, "rb") as fh:
        magic = fh.read(2)
    if magic != b"\x1f\x8b":
        note = dest.read_bytes()[:300].decode("utf-8", errors="replace").strip()
        print(f"  MCC {mcc}: not data yet ({note!r}). The file is likely being generated; re-run in ~1 hour.")
        dest.unlink(missing_ok=True)
        return None
    print(f"  MCC {mcc}: {dest.stat().st_size / 1e6:.1f} MB downloaded")
    return dest


def report_counts(conn):
    sys.path.insert(0, str(BASE_DIR))
    try:
        from server import carrier_for_mnc, country_for_mcc
    except Exception:
        carrier_for_mnc = lambda mcc, net: None  # noqa: E731
        country_for_mcc = lambda mcc: None  # noqa: E731
    total = conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]
    print(f"\nTotal cells in DB: {total}")
    by_country = {}
    by_carrier = {}
    for mcc, net, n in conn.execute("SELECT mcc, net, COUNT(*) FROM cells GROUP BY mcc, net"):
        country = country_for_mcc(mcc) or f"MCC {mcc}"
        by_country[country] = by_country.get(country, 0) + n
        carrier = carrier_for_mnc(mcc, net) or f"Unknown (MCC {mcc} / MNC {net})"
        by_carrier[carrier] = by_carrier.get(carrier, 0) + n
    for k in sorted(by_country):
        print(f"  {k}: {by_country[k]} cells")
    for k in sorted(by_carrier, key=lambda k: -by_carrier[k]):
        print(f"  {k}: {by_carrier[k]} cells")


def main():
    ap = argparse.ArgumentParser(description="OpenCellID bulk importer for CellRadar")
    ap.add_argument("--token", default=os.environ.get("OPENCELLID_TOKEN", ""),
                    help="OpenCellID API token (or set OPENCELLID_TOKEN)")
    ap.add_argument("--mcc", default=",".join(str(m) for m in DEFAULT_MCCS),
                    help="Comma-separated MCCs to download/import (default US 310,311,312 + Canada 302)")
    ap.add_argument("--file", action="append", default=[],
                    help="Local CSV/CSV.GZ file to import (repeatable); skips downloading")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="Path to cell_towers.db")
    args = ap.parse_args()

    wanted_mccs = {int(x) for x in args.mcc.split(",") if x.strip()}
    conn = sqlite3.connect(args.db)
    ensure_schema(conn)

    files = [Path(f) for f in args.file]
    if not files:
        if not args.token:
            print(
                "BLOCKED: OpenCellID bulk downloads require a free API token and none was provided.\n"
                "Get one: register at https://opencellid.org -> dashboard -> 'API Access Tokens' -> 'Show Token',\n"
                "then re-run:  OPENCELLID_TOKEN=pk.xxxx python3 import_opencellid.py",
                file=sys.stderr,
            )
            return 2
        for mcc in sorted(wanted_mccs):
            got = download_mcc(args.token, mcc, DOWNLOAD_DIR)
            if got:
                files.append(got)
        if not files:
            print("No data files obtained; nothing imported.", file=sys.stderr)
            return 1

    for f in files:
        if not f.exists():
            print(f"Missing file: {f}", file=sys.stderr)
            return 1
        import_file(conn, f, wanted_mccs)

    conn.execute("ANALYZE")
    conn.commit()
    report_counts(conn)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
