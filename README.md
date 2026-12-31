# CellRadar (Cell Tower Radar & Directional Hunter)

Andrew's self-hosted cell-tower radar on the NUC: directional compass radar
to the nearest tower (AT&T first) plus a tactical Leaflet map with an
estimated-RSRP coverage heatmap. Curated towers + OpenStreetMap/Overpass
fallback + OpenCellID measured sites, SQLite-cached. Signal numbers are
honest estimates (log-distance path loss), labeled with provenance.

- Serve: `python3 server.py` → 127.0.0.1:8099, Tailscale Serve HTTPS :8447.
  OpenRC service `cell-tower-radar` (supervise-daemon).
- Version: see `VERSION` / `static/version.json` / `/api/health`
  (v1.4.0, Dec 31, 2026).
- Tests: `python3 test_cellradar.py` (static checks + geometry units).
- Secrets/data stay out of git: `.opencellid-token`, `cell_towers.db`,
  `opencellid-data/`, logs (see `.gitignore`).

## v1.2.4 — Dec 24, 2026 (compass permission clear upfront)

- Andrew: the only way he got Safari's orientation-permission prompt
  was tapping Reset, and nothing made that clear upfront. Root cause:
  v1.2.0 removed the banner and hid the ask behind the first tap
  anywhere, so Reset looked like the secret trigger.
- Now, when iOS needs orientation permission and no heading is flowing
  yet, a labeled **Enable compass** card is visible immediately on
  load: "Allow orientation access so the radar points the right way as
  you turn your phone," with an **Allow orientation** button — the
  only control that asks (plus Try again in the help modal). Reset
  just resets trim again.
- States stay truthful: granted/heading flowing hides the card;
  denied or granted-but-no-heading switches it to a plain explanation
  with **How to fix** (help modal + retry + open-directly fallback);
  browsers without a permission API (Android/desktop) never see it.

## v1.2.3 — Dec 24, 2026 (map + heatmap together)

- Andrew: the tactical map shouldn't load in until the heatmap is
  also ready. An opaque loading gate now covers the map until BOTH
  base tiles have loaded and the first coverage heatmap draw (from
  the viewport tower fetch) is done, then they reveal together.
  Detail line says which half is still waiting; 8s tile fallback and
  fetch-failure path never trap the user behind the gate.

## v1.2.2 — Dec 15, 2026 (locked = green disk)

- Andrew's screenshot: pill read LOCKED ON (green) while the compass
  arrow and disk stayed blue. Now the whole disk eases blue → green
  when locked (same within-8° condition as the pill, so they never
  disagree): arrow, shaft, rings, crosshairs, frame border/glow,
  center hub, and E/S/W cardinals — N stays red. 0.6 s CSS transitions
  make it a graceful fade; jitter at the 8° boundary blends partway
  instead of snapping. Shaft color moved to a masked background-color
  so it can transition (gradients can't).

## v1.2.1 — Dec 15, 2026 (legend: tactical map only)

- Andrew: the signal-tier legend only explains the tactical heatmap
  colors, so why is it on Directional Radar — and the `-75…-90`
  ellipsis looked like truncated text not using its space.
- Legend row (tiers + OR/IN/DIN chip) now shows **only on the
  Tactical Map**; Directional Radar gets that header space back.
  `switchView` toggles it, hidden by default since radar is the
  landing view.
- Ranges use an en dash (`-75–-90`, `-90–-105`) and the row spreads
  across the full header width instead of clustering in the middle.

## v1.2.0 — Dec 15, 2026 (compass auto-ask + header on Awake/X line)

- Andrew: location asks automatically, why not compass — and drop the
  big "TAP TO ENABLE COMPASS" banner. Answer: Apple only honors
  `DeviceOrientationEvent.requestPermission()` from a user gesture;
  calling it on page load is rejected without ever prompting (unlike
  geolocation). Closest honest equivalent shipped: listeners attach on
  load (already-granted = headings flow, no banner), no banner in the
  normal state, and the **first tap anywhere** on the page asks
  automatically. Banner now only appears if actually blocked or
  granted-but-no-heading, with the same help modal / open-directly path.
- Header consolidated onto the launcher Awake/X line: embedded title
  row is 52px at `safe-area + 10px`, left side, width-capped clear of
  the pill. Location badge (HUDSONVILLE) and RELOAD button removed
  (reverse-geocode badge fetch removed with it), so carrier pills,
  view switcher, and legend all move up a row.

## v1.1.2 — Dec 15, 2026 (header + legend design)

- Andrew's screenshot: the launcher's floating Awake/X row overshadowed
  the brand badge, RELOAD button, and carrier pills, and the
  `AUTO: OUTDOOR` chip wrapped onto its own line under the RSRP legend.
- Embedded (launcher viewer) header now pads below the Awake/X row
  (`calc(env(safe-area-inset-top) + 76px)`, same pattern as the other
  services), so nothing in the header hides under the overlay.
- Legend + environment status are one line: bars emoji only (no "RSRP"
  text), no "AUTO:" prefix, environment abbreviated **OR** (Outdoor) /
  **IN** (Indoor) / **DIN** (Deep Indoor); full names stay in the chip
  title/aria-label. Detection logic unchanged.

## v1.1.1 — Dec 15, 2026 (compass permission inside Service Launcher)

- Andrew's screenshot: "Compass is blocked" modal inside the launcher
  viewer. Two causes, same family as the Dec 15 mic fix: (1) the
  launcher iframe was not delegating motion sensors to this
  cross-origin frame (fixed in Service Launcher v1.0.12:
  `accelerometer; gyroscope; magnetometer`); (2) CellRadar called
  `DeviceOrientationEvent.requestPermission()` on page load, which iOS
  only honors from a tap, then mislabeled the banner BLOCKED before any
  denial, triple-fired the request per tap (click+touchend+pointerup),
  and looped forever if permission was granted but no heading arrived.
- Now: permission is requested only from a tap, one request in flight,
  banner states are honest (tap-to-enable / blocked / granted-but-no-
  heading), the help modal names the actual outcome (denied vs error
  name vs granted-no-data, embedded vs direct) and offers "Open
  CellRadar directly ↗" before the delete-website-data last resort.
- Real proof is Andrew's iPhone tap: Allow prompt inside the launcher,
  heading moving on the rose.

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

## v1.3.0 — Dec 27, 2026 (Aero app-ification)

- No in-app name header (the Aero shell/window names the app); carrier
  pills + view switcher share one header row on desktop, stack on phone.
  Embedded narrow viewports keep the launcher Awake/✕ top clearance.
- The radar disc scales with the window (container-query units scale the
  arrow/shaft/hub/cardinals with it): maximized is a desktop grid with
  the disc taking the leftover space and prompt/calibration/telemetry in
  a right-hand column; phone stays a single column. No stray scrollbar.
- "Allow orientation" is gated to Apple touch devices with the
  orientation-permission API (touch + iOS platform + API, same gate as
  Snow Globe/FishDepth) — desktop Chrome exposes the API too, and a
  desktop window no longer gets a phone compass prompt.
- Auto light/dark already present; theme-color now follows the scheme.
- v1.3.1: desktop right-hand column vertically centered beside the disc.
- v1.3.2: top-hat header — carrier pills share the Aero Awake sun line, no blank band, no overlap.

## v1.4.0 — Dec 31, 2026 (orientation / signal honesty / pinch pop)

- Compass auto-enable: a grant on this origin (host+port) is remembered;
  next visit there is no upfront card and the first tap silently re-asks
  (Safari answers a remembered grant with no prompt). Never-granted
  origins still get the labeled card. Note iOS permission is per origin,
  so the Compass app (different port) cannot grant for CellRadar. The
  page also accepts an `aero-orientation` postMessage heading relay from
  the Aero shell origin if the launcher ever brokers sensors.
- Landscape heading fixed: webkitCompassHeading is device-top; the screen
  angle is now added (legacy window.orientation negated), invalid
  readings (accuracy -1) are skipped, and relative alpha is no longer
  treated as north.
- Signal estimate honesty: multi-band sites are priced per named band and
  the strongest (serving) band wins, reported in the UI; the number wears
  `≈` and a `±` uncertainty that widens for inferred data / guessed
  environment, labeled "model est., not measured" (a web page cannot read
  real RSRP). Radar target is strongest estimated signal (5G +5 dB
  preference), not nearest-5G-first.
- Environment flips damped: deep indoor now requires an actual building
  footprint, and env changes step through indoor (no 30 dB
  deep<->outdoor teleport like the Dec 31 -76 GOOD / -106 WEAK swing).
- Pinch-zoom release pop: fractional zoom (zoomSnap 0, no limit bounce),
  tile keepBuffer/no mid-zoom churn, heatmap towers union across fetches,
  and tower markers diff instead of full cluster rebuilds.
- "1 tower" singular; other-carrier hint shows when <=2 towers in view.
