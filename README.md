# CellRadar (Cell Tower Radar & Directional Hunter)

Andrew's self-hosted cell-tower radar on the NUC: directional compass radar
to the nearest tower (AT&T first) plus a tactical Leaflet map with an
estimated-RSRP coverage heatmap. Curated towers + OpenStreetMap/Overpass
fallback + OpenCellID measured sites, SQLite-cached. Signal numbers are
honest estimates (log-distance path loss), labeled with provenance.

- Serve: `python3 server.py` → 127.0.0.1:8099, Tailscale Serve HTTPS :8447.
  OpenRC service `cell-tower-radar` (supervise-daemon).
- Version: see `VERSION` / `static/version.json` / `/api/health`
  (v1.1.0, Dec 14, 2026 — first version-tracked release).
- Tests: `python3 test_cellradar.py` (static checks + geometry units).
- Secrets/data stay out of git: `.opencellid-token`, `cell_towers.db`,
  `opencellid-data/`, logs (see `.gitignore`).

## v1.1.0 — Dec 14, 2026 (Andrew's screenshot fixes)

- **Signal environment is automatic.** No more Outdoor/Indoor/Deep Indoor
  pills. A heuristic infers it from GPS accuracy, speed/movement,
  stationary time, and OSM building footprint (`GET /api/building`:
  inside / nearest-edge distance, cached, best-effort — unknown falls
  back to GPS alone). Near a building with good GPS while moving still
  reads Outdoor. Changes need ~8 s of agreement (no flapping). Shown as
  an `AUTO: …` status chip; tap/hover title explains the reasons.
- **Compass blocked banner** now retries the iOS motion-permission
  prompt from the tap, and if still blocked opens exact-step
  instructions (a web page cannot open iOS Settings directly; current
  iOS permission is per-site, so deleting Safari website data brings
  the prompt back).
- **Heatmap normalized:** best-server sampling (strongest tower per
  cell) at one flat 0.32 alpha across green/yellow/orange, red fringe
  fading out — overlaps no longer stack into opaque blobs, map stays
  readable, legend colors match the stops.
- Carrier options row centered; duplicate Wake control removed (the
  Service Launcher hub wake toggle applies).
- Compact RSRP legend (dBm + color dots) moved into the header under
  the Directional Radar / Tactical Map tabs, replacing the big map card.
- Tactical map shows the current estimated signal (from Directional
  Radar) above the tower-count pill, lower-left.
