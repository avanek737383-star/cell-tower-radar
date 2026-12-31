#!/usr/bin/env python3
"""
CellTower Radar & Directional Hunter Web Service
Standalone service on Alpine NUC with SQLite caching, OpenStreetMap/Overpass bbox fallback,
zoom-dependent viewport tower sampling, and real-time Azimuth/Bearing computation.
Port: 8099 (served via Tailscale HTTPS on port 8447)
"""

import os
import sys
import json
import time
import math
import sqlite3
import threading
import urllib.parse
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DB_PATH = BASE_DIR / "cell_towers.db"
PORT = 8099
HOST = "127.0.0.1"

CARRIER_COLORS = {
    "Verizon": "#ef4444",    # Crimson Red
    "AT&T": "#0ea5e9",       # Electric Blue
    "T-Mobile": "#ec4899",   # Vibrant Magenta
    "US Cellular": "#10b981",# Emerald Green
    "Other": "#8b5cf6"       # Violet
}

def read_version():
    try:
        return (BASE_DIR / "VERSION").read_text().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


VERSION = read_version()

# Environment attenuation model (Dec 2026 overhaul): the path-loss estimator is
# an outdoor line-of-sight model. Real reception indoors is far weaker, so the
# estimate is labeled with the environment. Since Dec 14, 2026 the UI
# auto-detects the environment (GPS accuracy/movement + building footprint
# via /api/building) instead of asking the user to pick it.
ENV_ATTENUATION_DB = {"outdoor": 0.0, "indoor": 18.0, "deep": 30.0}
ENV_LABELS = {
    "outdoor": "Est. outdoor signal",
    "indoor": "Est. indoor signal",
    "deep": "Est. deep-indoor signal",
}


def normalize_env(env):
    e = str(env or "outdoor").strip().lower()
    return e if e in ENV_ATTENUATION_DB else "outdoor"


MCC_COUNTRIES = {
    302: "Canada",
    310: "United States", 311: "United States", 312: "United States",
    313: "United States", 314: "United States", 315: "United States",
    316: "United States",
}
MCC_COUNTRY_SHORT = {"Canada": "Canada", "United States": "US"}


def country_for_mcc(mcc):
    try:
        return MCC_COUNTRIES.get(int(mcc))
    except (TypeError, ValueError):
        return None


def country_for_latlon(lat, lon):
    """Coarse country guess from coordinates (only used as a roaming hint)."""
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return None
    if 18.0 <= lat <= 22.6 and -161.0 <= lon <= -154.7:
        return "United States"  # Hawaii
    if 51.0 <= lat <= 71.6 and -180.0 <= lon <= -129.5:
        return "United States"  # Alaska
    if -141.1 <= lon <= -52.0:
        if lat >= 49.0:
            return "Canada"
        if lat >= 47.8 and -95.2 < lon <= -89.0:
            return "Canada"
        if lat >= 46.4 and -89.0 < lon <= -84.6:
            return "Canada"
        if lat >= 43.6 and -84.6 < lon <= -76.0:
            return "Canada"
        if lat >= 45.0 and -76.0 < lon <= -52.0:
            return "Canada"
    if 24.5 <= lat <= 49.5 and -125.0 <= lon <= -66.9:
        return "United States"
    return None


# Known MCC/MNC -> carrier mappings (US + Canada) for OpenCellID data
MNC_CARRIERS = {
    (310, 410): "AT&T", (310, 150): "AT&T", (310, 170): "AT&T",
    (310, 380): "AT&T", (310, 560): "AT&T", (310, 680): "AT&T",
    (311, 480): "Verizon", (310, 590): "Verizon", (311, 110): "Verizon",
    (310, 260): "T-Mobile", (310, 120): "T-Mobile", (310, 160): "T-Mobile",
    (310, 200): "T-Mobile", (310, 210): "T-Mobile", (310, 220): "T-Mobile",
    (310, 230): "T-Mobile", (310, 240): "T-Mobile", (310, 250): "T-Mobile",
    (310, 270): "T-Mobile", (310, 310): "T-Mobile", (310, 490): "T-Mobile",
    (310, 660): "T-Mobile", (310, 800): "T-Mobile",
    (311, 220): "US Cellular", (311, 580): "US Cellular",
    (302, 220): "Telus", (302, 221): "Telus", (302, 653): "Telus",
    (302, 610): "Bell", (302, 651): "Bell", (302, 690): "Bell",
    (302, 720): "Rogers", (302, 721): "Rogers",
    (302, 780): "SaskTel",
    (302, 500): "Freedom Mobile", (302, 490): "Freedom Mobile",
}
# Real MCC/MNC for carriers we may infer from OSM tags
CARRIER_MCC_MNC = {
    "AT&T": (310, 410),
    "Verizon": (311, 480),
    "T-Mobile": (310, 260),
    "US Cellular": (311, 220),
}
RADIO_LABELS = {"LTE": "4G LTE", "NR": "5G NR", "UMTS": "3G UMTS", "GSM": "2G GSM", "CDMA": "CDMA"}


def carrier_for_mnc(mcc, net):
    try:
        return MNC_CARRIERS.get((int(mcc), int(net)))
    except (TypeError, ValueError):
        return None

OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

# In-memory cache/cooldown tracking so panning does not hammer Overpass mirrors
_osm_lock = threading.Lock()
_osm_region_cache = {}          # (lat_bucket, lon_bucket) -> {"ts": float, "status": str}
_osm_global_backoff_until = 0.0 # epoch timestamp when all mirrors errored/rate-limited


def normalize_carrier(c):
    return (c or "").upper().replace("&", "").replace("-", "").replace(" ", "")


def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
    CREATE TABLE IF NOT EXISTS towers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        radio TEXT NOT NULL,
        carrier TEXT NOT NULL,
        mcc INTEGER,
        net INTEGER,
        area INTEGER,
        cell_id INTEGER,
        lat REAL NOT NULL,
        lon REAL NOT NULL,
        range_m INTEGER DEFAULT 3500,
        band TEXT,
        power_dbm REAL DEFAULT 43.0,
        notes TEXT,
        is_user_added INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_towers_lat_lon ON towers(lat, lon)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_towers_cell_id ON towers(cell_id)")

    # Overhaul migration (Dec 2026): provenance + inference flags so the UI can
    # be honest about which records are curated, OSM structures, or measured data.
    cols = {row[1] for row in c.execute("PRAGMA table_info(towers)")}
    if "source" not in cols:
        c.execute("ALTER TABLE towers ADD COLUMN source TEXT NOT NULL DEFAULT 'curated'")
    if "carrier_inferred" not in cols:
        c.execute("ALTER TABLE towers ADD COLUMN carrier_inferred INTEGER NOT NULL DEFAULT 0")
    if "band_inferred" not in cols:
        c.execute("ALTER TABLE towers ADD COLUMN band_inferred INTEGER NOT NULL DEFAULT 0")
    c.execute("UPDATE towers SET source='user' WHERE is_user_added=1 AND source='curated'")
    c.execute(
        "UPDATE towers SET source='osm', band_inferred=1 "
        "WHERE (notes LIKE 'OSM %' OR notes='OpenStreetMap Communications Mast/Tower') AND source='curated'"
    )
    c.execute("UPDATE towers SET carrier_inferred=1 WHERE source='osm' AND carrier='OSM Telecom'")

    # Phase 2 (Dec 2026): OpenCellID measured cells, populated by
    # import_opencellid.py. Kept separate from the curated towers table;
    # the curated rows act as an override layer at query time.
    c.execute("""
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
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_cells_lat ON cells(lat)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_cells_lon ON cells(lon)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_cells_mcc_net ON cells(mcc, net)")

    # Seed initial towers if empty
    c.execute("SELECT COUNT(*) FROM towers")
    if c.fetchone()[0] == 0:
        seed_towers = [
            # SE Michigan & Detroit Metro Macro Sites
            ("5G NR", "Verizon", 311, 480, 1024, 2819401, 42.5340, -82.5180, 4200, "n77 (3.7 GHz C-Band)", 46.0, "Monopole with high-capacity C-Band antennas", 0),
            ("4G LTE", "AT&T", 310, 410, 1024, 1928372, 42.5420, -82.5290, 5000, "B2 / B12 (700/1900 MHz)", 43.0, "Self-supporting lattice tower near riverbank", 0),
            ("5G NR", "T-Mobile", 310, 260, 1024, 3948201, 42.5280, -82.5090, 4800, "n41 (2.5 GHz Ultra Capacity)", 46.0, "Water tower co-location, multi-sector array", 0),
            ("4G LTE", "Verizon", 311, 480, 1025, 2819402, 42.5510, -82.5350, 4000, "B13 (700 MHz Long Range)", 43.0, "Suburban highway corridor coverage", 0),
            ("5G NR", "AT&T", 310, 410, 1025, 1928373, 42.5200, -82.5380, 4500, "n77 (3.7 GHz)", 46.0, "Rooftop stealth shroud deployment", 0),
            ("5G NR", "T-Mobile", 310, 260, 1025, 3948202, 42.5450, -82.4950, 5200, "n71 (600 MHz Extended Range)", 43.0, "High elevation rural mast", 0),

            # Lake Erie / Coastal Shores
            ("4G LTE", "Verizon", 311, 480, 2048, 5920191, 41.8480, -82.6250, 6000, "B13 / B4 (700/2100 MHz)", 43.0, "Lighthouse coastal relay tower", 0),
            ("5G NR", "T-Mobile", 310, 260, 2048, 4920192, 41.8600, -82.6400, 5500, "n71 / n41 Dual Band", 46.0, "Harbor marina macro site", 0),
            ("4G LTE", "AT&T", 310, 410, 2048, 3920193, 41.8390, -82.6180, 5000, "B12 / B2 (700/1900 MHz)", 43.0, "Shoreline emergency services co-locate", 0),

            # Metro Core (Detroit / Royal Oak / Troy / Warren)
            ("5G NR", "Verizon", 311, 480, 3012, 8192011, 42.3314, -83.0458, 2800, "n261 mmWave (28 GHz) + n77", 49.0, "Downtown Detroit high-density rooftop node", 0),
            ("5G NR", "AT&T", 310, 410, 3012, 7192012, 42.3350, -83.0490, 3000, "n77 C-Band + B2 LTE", 46.0, "Financial district commercial tower", 0),
            ("5G NR", "T-Mobile", 310, 260, 3012, 6192013, 42.3290, -83.0410, 3200, "n41 Ultra Capacity + n71", 46.0, "Riverfront plaza antenna installation", 0),
            ("5G NR", "Verizon", 311, 480, 3015, 8192040, 42.4890, -83.1440, 3800, "n77 (3.7 GHz C-Band)", 46.0, "Woodward Ave commercial corridor", 0),
            ("5G NR", "T-Mobile", 310, 260, 3015, 6192041, 42.4920, -83.1380, 4000, "n41 (2.5 GHz)", 46.0, "Water tank installation near I-696", 0),
            ("4G LTE", "AT&T", 310, 410, 3015, 7192042, 42.4850, -83.1500, 4500, "FirstNet B14 + B2", 44.0, "Public safety priority macro sector", 0),

            # Mid-Michigan / Saginaw / Flint
            ("4G LTE", "Verizon", 311, 480, 4001, 1102931, 44.0150, -83.4200, 6500, "B13 (700 MHz)", 43.0, "Saginaw Bay shoreline lattice tower", 0),
            ("5G NR", "T-Mobile", 310, 260, 4001, 2102932, 44.0320, -83.4500, 7000, "n71 (600 MHz Long Range)", 44.0, "Rural cooperative telecommunications pole", 0),
            ("4G LTE", "AT&T", 310, 410, 4001, 3102933, 44.0200, -83.4100, 6000, "B12 (700 MHz Low Band)", 43.0, "Highway M-25 coverage node", 0),

            # Western Michigan / Grand Rapids / St. Joseph
            ("5G NR", "Verizon", 311, 480, 5010, 4401921, 42.1120, -86.4900, 4800, "n77 C-Band", 46.0, "St. Joseph coastal bluff site", 0),
            ("4G LTE", "AT&T", 310, 410, 5010, 4401922, 42.1220, -86.5050, 5200, "B14 FirstNet + B2 LTE", 43.0, "Pierhead marina co-location", 0),
            ("5G NR", "T-Mobile", 310, 260, 5010, 4401923, 42.1050, -86.4800, 5000, "n41 Ultra Capacity", 46.0, "I-94 gateway macro site", 0)
        ]
        c.executemany("""
        INSERT INTO towers (radio, carrier, mcc, net, area, cell_id, lat, lon, range_m, band, power_dbm, notes, is_user_added)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, seed_towers)
    conn.commit()
    conn.close()


def haversine_distance_m(lat1, lon1, lat2, lon2):
    R = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return R * c


def calculate_bearing(lat1, lon1, lat2, lon2):
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_lambda = math.radians(lon2 - lon1)
    y = math.sin(delta_lambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(delta_lambda)
    bearing = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    return round(bearing, 1)


def bands_for(band_str=""):
    """Every band named in a site's band string, as (label, freq_mhz).

    A phone camps on the strongest band a site offers, not the fastest:
    a "n77 C-Band + B12 LTE" site 2 km away serves most phones on B12.
    The old estimator picked ONE frequency by whichever substring check
    ran first (low-band tokens won), so multi-band sites were priced by
    accident. Now each named band is priced and the best one wins, and
    the winning band is reported so the UI can say what it assumed.
    Unknown band (e.g. OpenCellID rows) falls back to a mid-band guess.
    """
    b = band_str or ""
    found = []
    if "C-Band" in b or "3.7" in b or "n77" in b:
        found.append(("n77 C-Band", 3700.0))
    if "2.5" in b or "n41" in b:
        found.append(("n41 2.5 GHz", 2500.0))
    if "B30" in b or "WCS" in b:
        found.append(("B30 WCS", 2350.0))
    if "B66" in b or "B4" in b or "AWS" in b or "n66" in b:
        found.append(("B66 AWS", 2100.0))
    if "B2" in b or "PCS" in b or "n25" in b:
        found.append(("B2 PCS", 1900.0))
    if "B14" in b or "FirstNet" in b:
        found.append(("B14 FirstNet", 750.0))
    if "700" in b or "600" in b or "B12" in b or "B13" in b or "n71" in b or "n5" in b or "Low Band" in b:
        found.append(("low band", 750.0))
    if "mmWave" in b:
        found.append(("mmWave", 28000.0))
    return found or [("mid band (assumed)", 1900.0)]


def estimate_signal_strength(dist_m, band_str="", env="outdoor"):
    """
    Estimates RSRP (dBm) and signal bars (1-5) using Log-Distance Path Loss model.
    The base model is outdoor line-of-sight; `env` applies the environment
    attenuation (indoor -18 dB, deep indoor -30 dB) before clamping.
    Quality tiers match the on-page RSRP legend: >-75 excellent, -75..-90 good,
    -90..-105 fair, below that fringe/weak.
    This is a MODEL, not a measurement: a web page cannot read the phone's
    real RSRP. Callers get the assumed serving band back so the UI can
    label the number as an estimate with its assumption attached.
    """
    d = max(dist_m, 20.0)
    tx_power = 44.0
    atten = ENV_ATTENUATION_DB[normalize_env(env)]
    best_rsrp, best_band = None, ""
    for label, freq_mhz in bands_for(band_str):
        path_loss = 20 * math.log10(freq_mhz) + 32 * math.log10(d) - 27.55
        cand = tx_power - path_loss - atten
        if best_rsrp is None or cand > best_rsrp:
            best_rsrp, best_band = cand, label
    rsrp = round(best_rsrp, 1)
    rsrp = max(min(rsrp, -48.0), -125.0)

    if rsrp >= -75:
        bars, quality = 5, "EXCELLENT"
    elif rsrp >= -90:
        bars, quality = 4, "GOOD"
    elif rsrp >= -105:
        bars, quality = 3, "FAIR"
    elif rsrp >= -118:
        bars, quality = 2, "WEAK"
    else:
        bars, quality = 1, "MARGINAL"

    return rsrp, bars, quality, best_band


def infer_osm_carrier(tags, idx):
    """Map OSM operator/brand/name tags cleanly when present, otherwise label clearly."""
    raw = " ".join(str(tags.get(k, "")) for k in ("operator", "brand", "network", "name", "description")).strip()
    upper = raw.upper()
    if "AT&T" in upper or "ATT" in upper or "CINGULAR" in upper or "FIRSTNET" in upper:
        return "AT&T"
    if "VERIZON" in upper or "VZW" in upper:
        return "Verizon"
    if "T-MOBILE" in upper or "TMOBILE" in upper or "SPRINT" in upper or "METROPCS" in upper:
        return "T-Mobile"
    if "US CELLULAR" in upper or "USCELLULAR" in upper:
        return "US Cellular"

    op = str(tags.get("operator") or tags.get("brand") or "").strip()
    if op:
        return op[:32]
    # No operator specified in OSM: alternate common carriers or mark "OSM Telecom"
    return "OSM Telecom"


def infer_osm_radio_and_band(tags, carrier, idx):
    """Returns (radio, band, radio_inferred). Band strings are always synthesized
    for OSM structures (OSM has no band data), so callers mark band_inferred=1."""
    tech = " ".join(str(tags.get(k, "")) for k in ("communication:mobile_phone", "telecom", "frequency", "description", "note")).lower()
    if "5g" in tech or "nr" in tech:
        radio = "5G NR"
        radio_inferred = False
    elif "4g" in tech or "lte" in tech:
        radio = "4G LTE"
        radio_inferred = False
    else:
        # No technology hint in the tags at all: this is a rotating guess.
        radio = "5G NR" if idx % 2 == 0 else "4G LTE"
        radio_inferred = True

    if carrier == "AT&T":
        band = "n77 C-Band / B12 LTE (OSM)" if radio == "5G NR" else "B12 / B2 LTE (OSM)"
    elif carrier == "Verizon":
        band = "n77 C-Band (OSM)" if radio == "5G NR" else "B13 / B66 LTE (OSM)"
    elif carrier == "T-Mobile":
        band = "n41 / n71 5G (OSM)" if radio == "5G NR" else "B2 / B66 LTE (OSM)"
    else:
        band = "Cellular Multi-Band (OSM)"
    return radio, band, radio_inferred


def fetch_osm_towers_bbox(south, west, north, east):
    """
    Query OpenStreetMap Overpass API for communication towers/masts in a bounded viewport
    and cache discovered nodes in SQLite (deduplicated by cell_id).
    Returns an osm_status string: 'ok', 'empty', 'cached_recent', 'backoff', 'unavailable'.
    """
    global _osm_global_backoff_until

    now = time.time()
    c_lat = (south + north) / 2.0
    c_lon = (west + east) / 2.0
    bucket = (round(c_lat, 1), round(c_lon, 1))

    with _osm_lock:
        if now < _osm_global_backoff_until:
            return "backoff"
        cached = _osm_region_cache.get(bucket)
        if cached and (now - cached["ts"]) < 300:
            return cached["status"]

    # Clamp query box safely to max ~0.85 deg span so public Overpass stays responsive
    south_q = max(-85.0, min(south, c_lat - 0.05) if (north - south) <= 0.85 else c_lat - 0.425)
    north_q = min(85.0, max(north, c_lat + 0.05) if (north - south) <= 0.85 else c_lat + 0.425)
    west_q = max(-180.0, west if (east - west) <= 0.85 else c_lon - 0.425)
    east_q = min(180.0, east if (east - west) <= 0.85 else c_lon + 0.425)

    query = (
        f"[out:json][timeout:5][bbox:{south_q:.4f},{west_q:.4f},{north_q:.4f},{east_q:.4f}];"
        f"(node[\"communication:mobile_phone\"=\"yes\"];"
        f"node[\"man_made\"=\"tower\"][\"tower:type\"=\"communication\"];"
        f"node[\"man_made\"=\"mast\"][\"tower:type\"=\"communication\"];);"
        f"out 60;"
    )
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")

    elements = None
    saw_rate_or_capacity = False
    deadline = time.time() + 7.5

    for mirror in OVERPASS_MIRRORS:
        remaining = deadline - time.time()
        if remaining <= 1.0:
            break
        try:
            req = urllib.request.Request(
                mirror,
                data=payload,
                headers={"User-Agent": "CellRadarNUC/1.1", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=min(5.0, remaining)) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                elements = body.get("elements", [])
                break
        except urllib.error.HTTPError as e:
            print(f"[!] Overpass HTTP error on {mirror}: {e.code}")
            if e.code in (429, 502, 503, 504):
                saw_rate_or_capacity = True
        except Exception as e:
            print(f"[!] Overpass error on {mirror}: {e}")

    with _osm_lock:
        now = time.time()
        if elements is None:
            _osm_global_backoff_until = now + (45.0 if saw_rate_or_capacity else 25.0)
            _osm_region_cache[bucket] = {"ts": now - 240.0, "status": "unavailable"}
            return "unavailable"

    inserted = 0
    if elements:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        for idx, el in enumerate(elements):
            if "lat" not in el or "lon" not in el:
                continue
            osm_id = int(el["id"])
            c.execute("SELECT 1 FROM towers WHERE cell_id = ? LIMIT 1", (osm_id,))
            if c.fetchone():
                continue

            tags = el.get("tags", {})
            carrier = infer_osm_carrier(tags, idx)
            radio, band, radio_inferred = infer_osm_radio_and_band(tags, carrier, idx)
            op_label = tags.get("operator") or tags.get("brand") or tags.get("name") or tags.get("description")
            notes = f"OSM {op_label}" if op_label else "OpenStreetMap Communications Mast/Tower"

            # Honest provenance: carrier is "inferred" unless OSM tags named a
            # real operator; band is always synthesized for OSM structures.
            carrier_inferred = 1 if (carrier == "OSM Telecom" or radio_inferred) else 0
            el_lat, el_lon = float(el["lat"]), float(el["lon"])
            if carrier in CARRIER_MCC_MNC:
                mcc, net = CARRIER_MCC_MNC[carrier]
            elif country_for_latlon(el_lat, el_lon) == "Canada":
                mcc, net = 302, None
            else:
                mcc, net = 310, None

            c.execute(
                """
                INSERT INTO towers (radio, carrier, mcc, net, area, cell_id, lat, lon, range_m, band, power_dbm, notes, is_user_added, source, carrier_inferred, band_inferred)
                VALUES (?, ?, ?, ?, 100, ?, ?, ?, 4500, ?, 44.0, ?, 0, 'osm', ?, 1)
                """,
                (radio, carrier, mcc, net, osm_id, el_lat, el_lon, band, str(notes)[:90], carrier_inferred),
            )
            inserted += 1
        conn.commit()
        conn.close()

    status = "ok" if inserted > 0 or len(elements) > 0 else "empty"
    with _osm_lock:
        _osm_region_cache[bucket] = {"ts": time.time(), "status": status}
    return status


# ---- Building footprint lookup (auto signal-env, Dec 14 2026) ----
# Answers "is this point inside an OSM building polygon, and how far is the
# nearest building edge?" so the UI heuristic can weigh indoor vs outdoor.
# Best-effort: Overpass busy/unreachable -> inside=null (unknown), and the
# UI falls back to GPS accuracy/movement alone. Cached ~11 m buckets.
_building_cache = {}  # (lat4, lon4) -> {"ts": float, "result": dict}


def _point_in_polygon(lat, lon, ring):
    """Ray casting; ring is [(lat, lon), ...]."""
    inside = False
    n = len(ring)
    for i in range(n):
        lat1, lon1 = ring[i]
        lat2, lon2 = ring[(i + 1) % n]
        if (lon1 > lon) != (lon2 > lon):
            lat_at = lat1 + (lon - lon1) * (lat2 - lat1) / (lon2 - lon1)
            if lat < lat_at:
                inside = not inside
    return inside


def _dist_to_ring_m(lat, lon, ring):
    """Min distance (m) from point to polygon edges, local flat projection."""
    kx = 111320.0 * max(0.2, math.cos(math.radians(lat)))
    ky = 110540.0
    px, py = lon * kx, lat * ky
    best = float("inf")
    n = len(ring)
    for i in range(n):
        ax, ay = ring[i][1] * kx, ring[i][0] * ky
        bx, by = ring[(i + 1) % n][1] * kx, ring[(i + 1) % n][0] * ky
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
        best = min(best, math.hypot(px - (ax + t * dx), py - (ay + t * dy)))
    return best


def building_lookup(lat, lon):
    """{inside: bool|None, near_m: float|None, status: str}"""
    key = (round(lat, 4), round(lon, 4))
    now = time.time()
    with _osm_lock:
        cached = _building_cache.get(key)
        if cached and (now - cached["ts"]) < 600:
            return cached["result"]
        if now < _osm_global_backoff_until:
            return {"inside": None, "near_m": None, "status": "backoff"}

    query = (
        f"[out:json][timeout:6];"
        f"way[\"building\"](around:70,{lat:.6f},{lon:.6f});"
        f"out geom;"
    )
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
    elements = None
    deadline = time.time() + 8.0
    for mirror in OVERPASS_MIRRORS:
        remaining = deadline - time.time()
        if remaining <= 1.0:
            break
        try:
            req = urllib.request.Request(
                mirror,
                data=payload,
                headers={"User-Agent": f"CellRadarNUC/{VERSION}", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=min(6.0, remaining)) as resp:
                elements = json.loads(resp.read().decode("utf-8")).get("elements", [])
                break
        except Exception as e:
            print(f"[!] Overpass building error on {mirror}: {e}")

    if elements is None:
        result = {"inside": None, "near_m": None, "status": "unavailable"}
        with _osm_lock:
            # Short negative cache so a busy Overpass isn't hammered per fix
            _building_cache[key] = {"ts": now - 480, "result": result}
        return result

    inside = False
    near_m = None
    for el in elements:
        geom = el.get("geometry") or []
        ring = [(g["lat"], g["lon"]) for g in geom if "lat" in g and "lon" in g]
        if len(ring) < 3:
            continue
        if _point_in_polygon(lat, lon, ring):
            inside = True
            near_m = 0.0
            break
        d = _dist_to_ring_m(lat, lon, ring)
        if near_m is None or d < near_m:
            near_m = d
    result = {
        "inside": inside,
        "near_m": round(near_m, 1) if near_m is not None else None,
        "status": "ok" if elements else "empty",
    }
    with _osm_lock:
        _building_cache[key] = {"ts": now, "result": result}
    return result


def zoom_limit_for(zoom):
    if zoom <= 5:
        return 30
    if zoom <= 7:
        return 50
    if zoom <= 9:
        return 100
    if zoom <= 11:
        return 180
    return 350


def spatial_sample_towers(items, south, west, north, east, max_count):
    """
    When zoomed out and a bounding box has more towers than max_count,
    thin evenly across a 2D viewport grid so cities/regions stay proportionally represented.
    """
    if len(items) <= max_count:
        return items

    lat_span = max(north - south, 0.001)
    if west <= east:
        lon_span = max(east - west, 0.001)
    else:
        lon_span = max((180.0 - west) + (east + 180.0), 0.001)

    grid_n = max(4, min(14, int(math.sqrt(max_count))))
    buckets = {}
    for item in items:
        ry = int(min(grid_n - 1, max(0, ((item["lat"] - south) / lat_span) * grid_n)))
        lon_offset = (item["lon"] - west) if west <= east or item["lon"] >= west else (180.0 - west + item["lon"] + 180.0)
        rx = int(min(grid_n - 1, max(0, (lon_offset / lon_span) * grid_n)))
        buckets.setdefault((ry, rx), []).append(item)

    sampled = []
    # Round-robin across grid cells until max_count is reached
    layer_idx = 0
    while len(sampled) < max_count:
        added_this_round = False
        for key in sorted(buckets.keys()):
            cell = buckets[key]
            if layer_idx < len(cell):
                sampled.append(cell[layer_idx])
                added_this_round = True
                if len(sampled) >= max_count:
                    break
        if not added_this_round:
            break
        layer_idx += 1

    return sampled


def fetch_cells_sites(south, west, north, east, cap=6000):
    """
    Cluster OpenCellID `cells` rows in a bbox into tower-like site dicts.
    Sectors sharing a ~110 m grid cell and network are one physical site.
    Returns [] when the cells table is empty (import has not run yet).
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        if west <= east:
            rows = conn.execute(
                "SELECT radio, mcc, net, area, cell_id, lat, lon, range_m, samples FROM cells "
                "WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? LIMIT ?",
                (south, north, west, east, cap),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT radio, mcc, net, area, cell_id, lat, lon, range_m, samples FROM cells "
                "WHERE lat BETWEEN ? AND ? AND (lon >= ? OR lon <= ?) LIMIT ?",
                (south, north, west, east, cap),
            ).fetchall()
        conn.close()
    except sqlite3.Error:
        return []

    clusters = {}
    for row in rows:
        r = dict(row)
        key = (round(r["lat"], 3), round(r["lon"], 3), r["mcc"], r["net"])
        cl = clusters.get(key)
        w = max(r["samples"] or 0, 1)
        if cl is None:
            cl = clusters[key] = {
                "mcc": r["mcc"], "net": r["net"], "cell_count": 0,
                "lat_w": 0.0, "lon_w": 0.0, "w_sum": 0,
                "range_m": 0, "first_cell_id": r["cell_id"], "first_area": r["area"],
                "radios": {},
            }
        cl["cell_count"] += 1
        cl["lat_w"] += r["lat"] * w
        cl["lon_w"] += r["lon"] * w
        cl["w_sum"] += w
        cl["range_m"] = max(cl["range_m"], r["range_m"] or 0)
        cl["radios"][r["radio"]] = cl["radios"].get(r["radio"], 0) + w

    sites = []
    for (glat, glon, mcc, net), cl in clusters.items():
        # Dominant radio by measurement samples (NR wins ties by dict order of preference below)
        best_radio = max(cl["radios"].items(), key=lambda kv: (kv[1], 1 if kv[0] == "NR" else 0))[0]
        radio_label = RADIO_LABELS.get(best_radio, best_radio)
        carrier = carrier_for_mnc(mcc, net) or "Other"
        sites.append({
            "id": f"ocid-{mcc}-{net}-{cl['first_area']}-{cl['first_cell_id']}",
            "radio": radio_label,
            "carrier": carrier,
            "mcc": mcc,
            "net": net,
            "area": cl["first_area"],
            "cell_id": cl["first_cell_id"],
            "lat": cl["lat_w"] / cl["w_sum"],
            "lon": cl["lon_w"] / cl["w_sum"],
            "range_m": cl["range_m"] or 3500,
            "band": f"{radio_label} (OpenCellID)",
            "power_dbm": 44.0,
            "notes": f"OpenCellID measured site · {cl['cell_count']} cell(s)",
            "is_user_added": 0,
            "source": "opencellid",
            "carrier_inferred": 0 if carrier != "Other" else 1,
            "band_inferred": 1,
            "cell_count": cl["cell_count"],
        })
    return sites


def enrich_tower(row, ref_lat, ref_lon, env="outdoor"):
    env = normalize_env(env)
    r = dict(row)
    dist_m = haversine_distance_m(ref_lat, ref_lon, r["lat"], r["lon"])
    bearing = calculate_bearing(ref_lat, ref_lon, r["lat"], r["lon"])
    rsrp, bars, quality, serving_band = estimate_signal_strength(dist_m, r.get("band", ""), env)
    # Honest uncertainty (Andrew, Dec 31 2026): this number is modeled from
    # distance + assumed band + guessed environment, never measured. The
    # ± widens when the inputs are inferred rather than known.
    source = r.get("source") or "curated"
    uncertainty = 8
    if source == "opencellid":
        uncertainty = 12
    elif source == "osm":
        uncertainty = 15
    if r.get("band_inferred"):
        uncertainty += 3
    if env != "outdoor":
        uncertainty += 4  # environment itself is a heuristic guess
    r["rsrp_uncertainty_db"] = uncertainty
    r["serving_band"] = serving_band
    r["distance_m"] = round(dist_m, 1)
    r["distance_mi"] = round(dist_m * 0.000621371, 2)
    r["distance_ft"] = round(dist_m * 3.28084)
    r["bearing_deg"] = bearing
    r["rsrp_dbm"] = rsrp
    r["bars"] = bars
    r["quality"] = quality
    r["carrier_color"] = CARRIER_COLORS.get(r["carrier"], CARRIER_COLORS["Other"])
    r["env"] = env
    r["env_label"] = ENV_LABELS[env]
    r["source"] = r.get("source") or "curated"
    r["carrier_inferred"] = bool(r.get("carrier_inferred"))
    r["band_inferred"] = bool(r.get("band_inferred"))
    tower_country = country_for_mcc(r.get("mcc"))
    user_country = country_for_latlon(ref_lat, ref_lon)
    r["mcc_country"] = tower_country
    r["roaming"] = bool(tower_country and user_country and tower_country != user_country)
    r["roaming_label"] = (
        f"Roaming ({MCC_COUNTRY_SHORT.get(tower_country, tower_country)})" if r["roaming"] else ""
    )
    return r


class TowerRequestHandler(BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/reverse-geocode":
            qs = urllib.parse.parse_qs(parsed.query)
            lat = qs.get("lat", ["42.8778"])[0]
            lon = qs.get("lon", ["-85.8300"])[0]
            url = f"https://api.bigdatacloud.net/data/reverse-geocode-client?latitude={lat}&longitude={lon}&localityLanguage=en"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "WeatherCellRadar/1.0"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    data = json.loads(resp.read().decode())
                    city = data.get("locality") or data.get("city") or "Georgetown Twp"
                    subdiv = data.get("principalSubdivisionCode", "US-MI")
                    state = subdiv.replace("US-", "") if "US-" in subdiv else "MI"
                    res_payload = {"status": "ok", "city": city, "state": state, "display_name": f"{city}, {state}"}
            except Exception:
                res_payload = {"status": "error", "city": "Ottawa County", "state": "MI", "display_name": "Georgetown Twp, MI"}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(res_payload).encode("utf-8"))
            return

        if path == "/api/building":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                b_lat = float(qs.get("lat", [42.8778])[0])
                b_lon = float(qs.get("lon", [-85.8300])[0])
            except ValueError:
                b_lat, b_lon = 42.8778, -85.8300
            result = building_lookup(b_lat, b_lon)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok", **result}).encode("utf-8"))
            return

        if path == "/version.json":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps({"name": "cell-tower-radar", "version": VERSION}).encode("utf-8")
            )
            return

        if path == "/api/towers":
            qs = urllib.parse.parse_qs(parsed.query)
            user_lat = float(qs.get("lat", [42.8778])[0])
            user_lon = float(qs.get("lon", [-85.8300])[0])
            carrier_filter = qs.get("carrier", ["ATT"])[0].upper()
            radius_km = float(qs.get("radius", [35.0])[0])
            env = normalize_env(qs.get("env", ["outdoor"])[0])
            zoom = int(float(qs.get("zoom", [13])[0]))
            limit_param = qs.get("limit", [None])[0]
            bbox_str = qs.get("bbox", [None])[0]

            bbox = None
            if bbox_str:
                try:
                    parts = [float(p) for p in bbox_str.split(",")]
                    if len(parts) == 4:
                        south = max(-85.0, min(85.0, parts[0]))
                        west = max(-180.0, min(180.0, parts[1]))
                        north = max(-85.0, min(85.0, parts[2]))
                        east = max(-180.0, min(180.0, parts[3]))
                        if south <= north:
                            bbox = (south, west, north, east)
                except ValueError:
                    bbox = None

            max_towers = zoom_limit_for(zoom)
            if limit_param is not None:
                try:
                    max_towers = max(10, min(500, int(limit_param)))
                except ValueError:
                    pass

            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            c = conn.cursor()

            if bbox:
                south, west, north, east = bbox
                if west <= east:
                    c.execute(
                        "SELECT * FROM towers WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                        (south, north, west, east),
                    )
                else:
                    c.execute(
                        "SELECT * FROM towers WHERE lat BETWEEN ? AND ? AND (lon >= ? OR lon <= ?)",
                        (south, north, west, east),
                    )
                rows = [dict(r) for r in c.fetchall()]
                conn.close()

                lat_span = north - south
                lon_span = (east - west) if west <= east else ((180.0 - west) + (east + 180.0))

                osm_status = "cached"
                # Fetch live OSM towers when zoomed in enough (<= ~1.2 deg span) and local DB has few towers in view
                if len(rows) < 4:
                    if zoom >= 9 and lat_span <= 1.2 and lon_span <= 1.2:
                        osm_status = fetch_osm_towers_bbox(south, west, north, east)
                        if osm_status == "ok":
                            conn = sqlite3.connect(DB_PATH)
                            conn.row_factory = sqlite3.Row
                            c = conn.cursor()
                            if west <= east:
                                c.execute(
                                    "SELECT * FROM towers WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                                    (south, north, west, east),
                                )
                            else:
                                c.execute(
                                    "SELECT * FROM towers WHERE lat BETWEEN ? AND ? AND (lon >= ? OR lon <= ?)",
                                    (south, north, west, east),
                                )
                            rows = [dict(r) for r in c.fetchall()]
                            conn.close()
                    else:
                        osm_status = "zoom_in_to_fetch"

                norm_filter = normalize_carrier(carrier_filter)
                matched = []
                other_carriers = 0
                for r in rows:
                    if norm_filter != "ALL" and normalize_carrier(r["carrier"]) != norm_filter:
                        other_carriers += 1
                        continue
                    matched.append(enrich_tower(r, user_lat, user_lon, env))

                # Phase 2: merge OpenCellID measured sites; curated/user rows
                # override a measured site within 200 m on the same carrier.
                cell_sites = fetch_cells_sites(south, west, north, east)
                if cell_sites:
                    curated_pts = [
                        (m["lat"], m["lon"], normalize_carrier(m["carrier"]))
                        for m in matched if m.get("source") in ("curated", "user")
                    ]
                    for site in cell_sites:
                        if norm_filter != "ALL" and normalize_carrier(site["carrier"]) != norm_filter:
                            continue
                        overridden = any(
                            normalize_carrier(site["carrier"]) == p_car
                            and haversine_distance_m(site["lat"], site["lon"], p_lat, p_lon) < 200.0
                            for p_lat, p_lon, p_car in curated_pts
                        )
                        if not overridden:
                            matched.append(enrich_tower(site, user_lat, user_lon, env))

                matched.sort(key=lambda x: (-(x["rsrp_dbm"] + (5 if "5G" in x.get("radio", "") else 0)), x["distance_m"]))
                total_in_bbox = len(matched)
                result = spatial_sample_towers(matched, south, west, north, east, max_towers)

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps(
                        {
                            "status": "ok",
                            "mode": "bbox",
                            "zoom": zoom,
                            "limit": max_towers,
                            "total_in_bbox": total_in_bbox,
                            "other_carriers_in_bbox": other_carriers,
                            "count": len(result),
                            "osm_status": osm_status,
                            "env": env,
                            "env_label": ENV_LABELS[env],
                            "towers": result,
                        }
                    ).encode("utf-8")
                )
                return

            # Legacy / Directional Radar radius mode (anchored around GPS user_lat, user_lon)
            c.execute("SELECT * FROM towers")
            rows = [dict(r) for r in c.fetchall()]
            conn.close()

            nearby_count = sum(
                1 for r in rows if haversine_distance_m(user_lat, user_lon, r["lat"], r["lon"]) < (radius_km * 1000.0)
            )
            osm_status = "cached"
            if nearby_count < 3 and radius_km <= 80:
                deg = min(radius_km, 30.0) / 111.0
                cos_lat = max(0.2, math.cos(math.radians(user_lat)))
                osm_status = fetch_osm_towers_bbox(
                    user_lat - deg,
                    user_lon - (deg / cos_lat),
                    user_lat + deg,
                    user_lon + (deg / cos_lat),
                )
                if osm_status == "ok":
                    conn = sqlite3.connect(DB_PATH)
                    conn.row_factory = sqlite3.Row
                    c = conn.cursor()
                    c.execute("SELECT * FROM towers")
                    rows = [dict(r) for r in c.fetchall()]
                    conn.close()

            norm_filter = normalize_carrier(carrier_filter)
            result = []
            for r in rows:
                if norm_filter != "ALL" and normalize_carrier(r["carrier"]) != norm_filter:
                    continue
                dist_m = haversine_distance_m(user_lat, user_lon, r["lat"], r["lon"])
                if dist_m > (radius_km * 1000.0):
                    continue
                result.append(enrich_tower(r, user_lat, user_lon, env))

            # Phase 2: merge OpenCellID measured sites within the radius
            deg_lat = radius_km / 111.0
            cos_lat_r = max(0.2, math.cos(math.radians(user_lat)))
            deg_lon = deg_lat / cos_lat_r
            cell_sites = fetch_cells_sites(
                user_lat - deg_lat, user_lon - deg_lon, user_lat + deg_lat, user_lon + deg_lon
            )
            if cell_sites:
                curated_pts = [
                    (t["lat"], t["lon"], normalize_carrier(t["carrier"]))
                    for t in result if t.get("source") in ("curated", "user")
                ]
                for site in cell_sites:
                    if norm_filter != "ALL" and normalize_carrier(site["carrier"]) != norm_filter:
                        continue
                    if haversine_distance_m(user_lat, user_lon, site["lat"], site["lon"]) > radius_km * 1000.0:
                        continue
                    overridden = any(
                        normalize_carrier(site["carrier"]) == p_car
                        and haversine_distance_m(site["lat"], site["lon"], p_lat, p_lon) < 200.0
                        for p_lat, p_lon, p_car in curated_pts
                    )
                    if not overridden:
                        result.append(enrich_tower(site, user_lat, user_lon, env))

            # Strongest estimated signal first (5G gets a 5 dB preference, the way
            # a phone prefers NR when it is close) — NOT nearest-5G-first, which
            # pointed the radar at a far weak 5G site over a strong near LTE one.
            result.sort(key=lambda x: (-(x["rsrp_dbm"] + (5 if "5G" in x.get("radio", "") else 0)), x["distance_m"]))

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "status": "ok",
                        "mode": "radius",
                        "count": len(result),
                        "osm_status": osm_status,
                        "env": env,
                        "env_label": ENV_LABELS[env],
                        "towers": result,
                    }
                ).encode("utf-8")
            )
            return

        if path == "/api/nearest":
            qs = urllib.parse.parse_qs(parsed.query)
            user_lat = float(qs.get("lat", [42.8778])[0])
            user_lon = float(qs.get("lon", [-85.8300])[0])
            carrier = qs.get("carrier", ["ATT"])[0].upper()
            env = normalize_env(qs.get("env", ["outdoor"])[0])

            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute("SELECT * FROM towers")
            rows = [dict(r) for r in c.fetchall()]
            conn.close()

            closest = None
            min_dist = float("inf")
            norm_filter = normalize_carrier(carrier)
            for r in rows:
                if norm_filter != "ALL" and normalize_carrier(r["carrier"]) != norm_filter:
                    continue
                d = haversine_distance_m(user_lat, user_lon, r["lat"], r["lon"])
                if d < min_dist:
                    min_dist = d
                    closest = r

            if closest:
                closest = enrich_tower(closest, user_lat, user_lon, env)

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok", "nearest": closest}).encode("utf-8"))
            return

        if path == "/api/health":
            conn = sqlite3.connect(DB_PATH)
            db_count = conn.execute("SELECT COUNT(*) FROM towers").fetchone()[0]
            try:
                cells_count = conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]
            except sqlite3.Error:
                cells_count = 0
            conn.close()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "status": "running",
                        "service": "CellTower Radar Hunter",
                        "version": VERSION,
                        "port": PORT,
                        "cached_towers": db_count,
                        "opencellid_cells": cells_count,
                    }
                ).encode("utf-8")
            )
            return

        # Static files
        if path == "/" or path == "/index.html":
            file_path = STATIC_DIR / "index.html"
            if file_path.exists():
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                with open(file_path, "rb") as f:
                    self.wfile.write(f.read())
                return

        self.send_response(404)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/towers":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body)
                radio = str(data.get("radio", "5G NR")).strip()
                carrier = str(data.get("carrier", "Verizon")).strip()
                lat = float(data.get("lat", 0.0))
                lon = float(data.get("lon", 0.0))
                band = str(data.get("band", "C-Band")).strip()
                notes = str(data.get("notes", "User Sighted Cell Tower")).strip()

                conn = sqlite3.connect(DB_PATH)
                c = conn.cursor()
                c.execute(
                    """
                    INSERT INTO towers (radio, carrier, mcc, net, area, cell_id, lat, lon, range_m, band, notes, is_user_added)
                    VALUES (?, ?, 310, 410, 999, 99999, ?, ?, 4000, ?, ?, 1)
                    """,
                    (radio, carrier, lat, lon, band, notes),
                )
                new_id = c.lastrowid
                conn.commit()
                conn.close()

                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "created", "id": new_id}).encode("utf-8"))
                return
            except Exception as e:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
                return

        self.send_response(404)
        self.end_headers()


if __name__ == "__main__":
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), TowerRequestHandler)
    print(f"[*] CellTower Radar Server listening on http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()
