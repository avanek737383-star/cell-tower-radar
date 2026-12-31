#!/usr/bin/env python3
"""Static + unit checks for CellRadar (Dec 14, 2026 batch)."""
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
html = open(os.path.join(ROOT, "static", "index.html")).read()
server_src = open(os.path.join(ROOT, "server.py")).read()
fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# Removed controls stay removed (Andrew, Dec 14 2026)
for gone in ('data-env=', 'class="env-pill', "SIGNAL ENV:", 'id="wake-toggle"',
             "wakeLock", "WAKE ON", 'id="signal-legend"', "signal-legend-card",
             "selectedEnv", "cellradar-env", "ALLOW MOTION IN SAFARI SETTINGS"):
    check(f"removed: {gone}", gone not in html)

# Auto signal environment
for needle in ("inferSignalEnv", "applyEnvInference", "maybeFetchBuilding",
               "/api/building", 'id="env-chip"', "🌤️ OR", "🏠 IN", "🏢 DIN",
               "buildingInside", "stationarySec"):
    check(f"auto-env: {needle}", needle in html)
check("env hysteresis 8s", ">= 8000" in html)

# Compass banner -> retry prompt, then instructions modal
for needle in ('id="compass-modal-backdrop"', "openCompassHelp",
               "requestCompassAccess(true)", "Website Data",
               "can't open iOS Settings", "Compass blocked"):
    check(f"compass: {needle}", needle in html)

# v1.1.1: gesture-only permission request, honest states, direct fallback
for needle in ("compassRequestInFlight", "compassGrantedNoData",
               "Compass granted, no heading",
               'id="btn-compass-open-direct"', "Open CellRadar directly",
               'id="compass-modal-context"', "compassLastOutcome",
               "window.top !== window.self"):
    check(f"compass v1.1.1: {needle}", needle in html)
check("no on-load permission request", "grantedOnLoad" not in html
      and "requestCompassAccess(false, " not in html)
check("no hidden first-tap-anywhere handler for never-granted (v1.2.4)",
      "onFirstInteraction" not in html and "silentReask" in html
      and html.index("rememberedGrant") < html.index("silentReask"))
check("requestPermission called in exactly one place (gesture handler path)",
      html.count("await DeviceOrientationEvent.requestPermission()") == 1)

# v1.1.2 design (Andrew, Dec 15 2026): legend + env chip one line, no
# RSRP text, no AUTO: prefix, OR/IN/DIN (header name row removed in
# v1.3.0; v1.3.2 top-hat: pill row shares the Awake sun line)
for needle in ("document.documentElement.classList.add('embedded')",
               "html.embedded #header",
               "calc(env(safe-area-inset-top) + 28px)",
               "html.embedded .filter-bar",
               "padding-right: 54px",
               "flex-wrap: nowrap",
               "OR = Outdoor", "DIN = Deep Indoor", "ENV_NAME"):
    check(f"design v1.1.2: {needle}", needle in html)
for gone in ("📶 RSRP", "AUTO: OUTDOOR", "AUTO: INDOOR", "AUTO: DEEP INDOOR"):
    check(f"design v1.1.2 removed: {gone}", gone not in html)
check("env chip inside legend row (same level)",
      html.index('id="legend-row"') < html.index('id="env-chip"') < html.index("</header>"))

# Carrier row centered
check("carrier row centered", "justify-content: safe center" in html)

# Compact legend under the tabs, dots match heatmap stops
check("legend under tabs",
      html.index('id="tab-map"') < html.index('id="legend-row"') < html.index("</header>"))
for hexcol in ("#10b981", "#eab308", "#f97316", "#ef4444"):
    check(f"legend color {hexcol}", hexcol in html)

# Heatmap: best-server, flat alpha, no stacking gradients
check("heatmap flat alpha", "HEATMAP_ALPHA = 0.32" in html)
check("heatmap best-server", "best = rsrp" in html or "rsrp > best" in html)
check("heatmap no radial gradients", "createRadialGradient" not in html)
check("heatmap uses Leaflet ll.lng (not ll.lon)", "ll.lng" in html and "ll.lon" not in html)

# Current est. signal above tower count on tactical map
check("map signal pill above status pill",
      html.index('id="map-signal-pill"') < html.index('id="map-status-pill"'))
check("map signal updated from telemetry", "map-signal-pill" in html.split("updateTelemetryUI")[1])

# Server: building endpoint + version plumbing
for needle in ('"/api/building"', '"/version.json"', '"version": VERSION',
               "def building_lookup", "def _point_in_polygon"):
    check(f"server: {needle}", needle in server_src)

version = open(os.path.join(ROOT, "VERSION")).read().strip()
check("VERSION semver-ish", version.count(".") == 2 and all(p.isdigit() for p in version.split(".")))
vj = json.load(open(os.path.join(ROOT, "static", "version.json")))
check("version.json matches VERSION", vj.get("version") == version)

# Geometry units (import server without running it)
spec = importlib.util.spec_from_file_location("cellradar_server", os.path.join(ROOT, "server.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
square = [(42.0, -85.0), (42.0, -84.999), (42.001, -84.999), (42.001, -85.0)]
check("point inside building", mod._point_in_polygon(42.0005, -84.9995, square) is True)
check("point outside building", mod._point_in_polygon(42.002, -84.9995, square) is False)
d = mod._dist_to_ring_m(42.0015, -84.9995, square)
check(f"distance to edge ~55m (got {d:.0f})", 40 < d < 75)
check("server VERSION matches file", mod.VERSION == version)
check("env attenuation intact", mod.ENV_ATTENUATION_DB == {"outdoor": 0.0, "indoor": 18.0, "deep": 30.0})

# v1.2.0 (Andrew, Dec 15 2026): location badge + RELOAD removed (its
# no-banner first-tap-anywhere compass ask was superseded by the
# visible upfront prompt in v1.2.4 below)
for gone in ("brand-badge", "btn-force-reload", ">RELOAD</span>", "TAP TO ENABLE COMPASS",
             "forceClearCacheAndReload", "/api/reverse-geocode?lat="):
    check(f"v1.2.0 removed: {gone}", gone not in html)

# v1.2.1 (Andrew, Dec 15 2026): legend is tactical-map only (hidden on
# Directional Radar), ranges use an en dash not an ellipsis (the old
# "-75\u2026-90" read like truncated text), row spans the full width
check("legend hidden by default (radar is the default view)",
      'id="legend-row" hidden' in html)
check("legend hidden CSS beats flex", ".legend-row[hidden] { display: none; }" in html)
check("switchView toggles legend for map only",
      "document.getElementById('legend-row').hidden = view !== 'map';" in html)
check("legend ranges use en dash", "-75\u2013-90" in html and "-90\u2013-105" in html)
check("no ellipsis ranges left", "-75\u2026-90" not in html and "-90\u2026-105" not in html)
check("legend row uses full width", "justify-content: space-between" in html)

# v1.2.2 (Andrew, Dec 15 2026): locked state turns the whole radar disk
# green gracefully — arrow, shaft, rings, crosshairs, frame glow, hub,
# E/S/W cardinals (N stays red) — on the same <=8° condition as the pill
for needle in ('id="radar-frame"', ".radar-frame.locked .directional-arrow",
               ".radar-frame.locked .pointer-shaft",
               ".radar-frame.locked .radar-ring",
               ".radar-frame.locked .crosshair-h",
               ".radar-frame.locked .radar-center-hub",
               ".radar-frame.locked .card-s",
               "border-bottom-color: var(--radar-green)",
               "transition: border-bottom-color 0.6s ease",
               "radarFrame.classList.add('locked')",
               "radarFrame.classList.remove('locked')"):
    check(f"v1.2.2 lock-green: {needle[:44]}", needle in html)
check("lock-green driven by same 8-degree condition as pill",
      html.index("Math.abs(relDiff) <= 8") < html.index("radarFrame.classList.add('locked')")
      < html.index("pillText.innerText = `LOCKED ON"))
check("north stays red when locked",
      ".radar-frame.locked .card-n" not in html)
check("shaft uses mask so its color can transition",
      "mask-image: linear-gradient(to bottom, #000, transparent)" in html)

# v1.2.3 (Andrew, Dec 24 2026): map + heatmap reveal together
for needle in ('id="map-loading-gate"', "Loading map + coverage heatmap",
               "mapTilesReady", "mapHeatmapReady", "updateMapGate",
               "darkLayer.once('load'", "markHeatmapReady();"):
    check(f"v1.2.3 gate: {needle[:40]}", needle in html)
check("gate reveals only when both ready",
      "mapTilesReady && (mapHeatmapReady || !coverageEnabled)" in html)
check("gate fallback timeout", "setTimeout(() => { mapTilesReady = true; updateMapGate(); }, 8000)" in html)

# v1.2.4 (Andrew, Dec 24 2026): orientation permission prompt is clear
# upfront — visible labeled Enable compass card on load when iOS needs
# permission, only its Allow orientation button asks (Reset never does),
# denied/no-heading explain + How to fix, no-permission-API browsers
# never see the card, granted heading hides it
for needle in ('id="compass-prompt"', 'id="compass-prompt-title"',
               'id="compass-prompt-detail"', "🧭 Enable compass",
               "Allow orientation access so the radar points the right way",
               ">Allow orientation</button>", "showCompassNeededPrompt()",
               "compassBlocked", "How to fix", "hideCompassPrompt()",
               "Orientation access was denied",
               "Compass granted, no heading"):
    check(f"v1.2.4 prompt: {needle[:44]}", needle in html)
check("prompt card before calibration/Reset strip",
      html.index('id="compass-prompt"') < html.index('id="btn-reset-calib"'))
check("Reset handler only resets trim (never asks permission)",
      "requestPermission" not in html.split("btn-reset-calib")[1].split("updateCalibLabel")[0]
      and "requestCompassAccess" not in html.split("btn-reset-calib")[1].split("updateCalibLabel")[0])
check("non-iOS path hides prompt, just listens",
      "no prompt card at" in html and html.count("hideCompassPrompt()") >= 3)
check("heading arrival hides prompt",
      html.index("compassLiveDataSeen = true") < html.index("hideCompassPrompt();", html.index("compassLiveDataSeen = true")))

# v1.3.0 Aero app-ification (Andrew, Dec 27, 2026): no in-app name
# header, disc scales with the window (desktop grid: disc left,
# telemetry column right; phone single column), no stray scrollbar,
# orientation prompt gated to Apple touch devices with the permission
# API (touch + iOS platform + API, like Snow Globe/FishDepth) so a
# desktop window never sees "Allow orientation"
for gone in ("brand-title", "header-primary", "<span>📡 CellRadar</span>"):
    check(f"v1.3.0 name header removed: {gone}", gone not in html)
for needle in ("appleTouchDevice", "needsOrientationPermission()",
               "navigator.maxTouchPoints", "(pointer: coarse)",
               "platform === 'MacIntel' && maxTouchPoints > 1",
               "if (!needsOrientationPermission()) return; // never prompt on desktop",
               "if (needsOrientationPermission()) {",
               "@media (min-width: 900px)",
               'grid-template-areas: "disc ." "disc prompt" "disc calib" "disc telemetry" "disc ."',
               "width: min(82vw, 44dvh, 420px)",
               "width: min(100%, calc(100dvh - 210px), 820px)",
               "container-type: size", "15.5cqw",
               "scrollbar-width: none", "height: 100dvh",
               'media="(prefers-color-scheme: light)"',
               "prefers-color-scheme: light"):
    check(f"v1.3.0: {needle[:48]}", needle in html)
check("prompt gate requires all three (touch+iOS+API)",
      html.index("function needsOrientationPermission()")
      < html.index("typeof DeviceOrientationEvent.requestPermission === 'function'")
      < html.index("function showCompassPrompt"))
check("carrier pills are the first header controls now",
      html.index('data-carrier="AT&T"') < html.index('id="tab-radar"'))

# v1.4.0 (Andrew, Dec 31, 2026): orientation auto-enable, signal honesty,
# env-flip damping, pinch-zoom pop
for needle in ("cellradar-orientation-granted", "rememberedGrant",
               "silentReask", "Compass re-enable",
               "aero-orientation", "applyHeading",
               "webkitCompassAccuracy !== -1",
               "e.webkitCompassHeading + getScreenOrientationOffset()",
               "return -window.orientation;",
               "zoomSnap: 0", "bounceAtZoomLimits: false",
               "keepBuffer: 4", "updateWhenZooming: false",
               "heatmapTowers", "towerMarkerById", "clusterBucket",
               "animate: false",
               "rsrp_uncertainty_db", "serving_band", "not measured",
               "model est.", "freqsForBandJs",
               "inp.buildingInside !== true",
               "tower${shown === 1"):
    check(f"v1.4.0: {needle[:48]}", needle in html or needle in server_src)
check("relative alpha no longer treated as north",
      "else if (!hasAbsoluteCompass" not in html)
check("radar target strongest-signal, not 5G-first",
      "score(b) - score(a)" in html and "const a5" not in html)
check("server sort strongest-signal", "x[\"rsrp_dbm\"] + (5 if" in server_src)
check("deep indoor requires building footprint",
      "if (env === 'deep' && inp.buildingInside !== true) env = 'indoor';" in html)
check("no two-level env jump", "Math.abs(LEVELS[target] - LEVELS[detectedEnv]) > 1" in html)

# Signal model units: best named band wins and is reported
r_cband_only = mod.estimate_signal_strength(2270, "n77 C-Band (3.7 GHz)", "outdoor")
r_multi = mod.estimate_signal_strength(2270, "n77 C-Band + B12 LTE", "outdoor")
check(f"multi-band site served by low band ({r_multi[0]} > {r_cband_only[0]})",
      r_multi[0] > r_cband_only[0] + 10 and r_multi[3] == "low band")
r_tmo = mod.estimate_signal_strength(2270, "n41 / n71 5G (OSM)", "outdoor")
check("n41/n71 site served by low band", r_tmo[3] == "low band" and r_tmo[0] > -100)
r_unknown = mod.estimate_signal_strength(1000, "5G NR (OpenCellID)", "outdoor")
check("unknown band labeled assumed", r_unknown[3] == "mid band (assumed)")
check("bands_for parses all named bands",
      len(mod.bands_for("n77 C-Band + B2/B12")) == 3)
enr = mod.enrich_tower({"lat": 42.9, "lon": -85.8, "band": "n77 C-Band + B12",
                        "carrier": "AT&T", "radio": "5G NR", "source": "osm",
                        "band_inferred": 1, "mcc": 310},
                       42.8778, -85.83, "indoor")
check(f"uncertainty widens for inferred+indoor (got {enr['rsrp_uncertainty_db']})",
      enr["rsrp_uncertainty_db"] == 15 + 3 + 4 and enr["serving_band"] == "low band")

print(f"\n{len(fails)} failure(s)")
sys.exit(1 if fails else 0)
