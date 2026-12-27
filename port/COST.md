# Live updates and idle-screen cost

Counted from the code in `worker/app/{hub,idle,cal,live}*.blood` and `worker/worker.js` for
**one screen** over 24 hours. Durable Object requests and D1 queries are counted separately;
R2/weather/upstream fetches are not D1 and are noted where relevant.

## Idle slideshow screen (`/hub/idle/`)

The idle page has no EventSource/WebSocket and no Durable Object at all (`idle.html` loads
`idle.js`, not `hub.js`). `idle.js` ticks the clock in the browser and reloads the page every
10 minutes, so one idle screen makes **144 page loads/day**.

Per page load:
- 0 Durable Object requests, 0 WebSocket wakes.
- Signed-in adult: ~9 D1 queries
  - 1 session bundle (`open_ctx`, one joined D1 query)
  - 2 slideshow config (`INSERT OR IGNORE` + `SELECT` in `slideshow_config`)
  - 1 visible photos
  - 2 board lookup + visible strokes (only if a board exists; 1 otherwise)
  - 2.33 chores read cache (generation + cache get; store once per 30 s)
  - 1 weather coordinates lookup (`coords_for`)
- Paired screen: the above plus 2 device lookup + household load, and 1 `last_seen_at` update
  at most every 5 minutes (≈0.33/load amortised): ~11.3 D1 queries/load.
- Night time skips rendering slides but still runs the same state queries.

**Idle slideshow per day: 0 object requests; ≈1,300 D1 queries (signed-in) or ≈1,630 (paired).**
The screen itself is in the browser; no live traffic is sent while it sits idle.

## Hub screen with live SSE connected (`/hub/events`)

One hibernating WebSocket per screen; all screens in a household share one `HubLive` DO named
`household:<id>` (alarms are per household, so N connected screens cost the same alarms as one).
Heartbeats are Worker-side `: still here` comments and never wake the DO.

- **Object requests/day:** 8,641 per connected household — 1 WebSocket upgrade + 8,640 10 s
  alarms while at least one socket is open. Each local write that publishes adds 1 DO request.
  On the last socket close the DO cancels its alarm, so a disconnected/asleep screen costs
  **0 object requests and 0 live D1 queries** until it reconnects.
- **Reconnect catch-up:** on connect the DO schedules a 100 ms alarm; it computes the current
  fingerprint, compares it with the stored last fingerprint, and broadcasts `changed` if data
  moved while the screen was away (the one catch-up alarm is included in 8,640/day).
- **D1 queries per alarm:** 10 base + 1 per calendar source + ≈0.67 average cache write:
  - 1 clock (`SELECT unixepoch()`)
  - 1 household timezone/workspace/projects row
  - 2 chore cache reads (generation + read cache) + 1 write every 30 s
  - 3 list cache reads (configured list rows + generation + read cache) + 1 write every 30 s
  - 1 visible photos
  - 1 board revisions
  - 1 calendar source list + 1 cached read per calendar source (no feed fetch in cached-only check)
- **D1 queries/day:** ≈92,160 + 8,640 × (number of calendar sources) per connected household.

`/hub/` pages themselves also refresh every 5 minutes (`hx-trigger="every 300s, refresh"`) and
when a `changed` event arrives; those page/read-cache queries are regular page traffic, not
live transport. Live transport for a sleeping/idle slideshow screen is zero; for a connected
hub screen it is ~8.6k DO requests and ~92k D1 queries/day (~10.7 per 10 s alarm), which is a
small fraction of Workers/D1 included limits but is dominated by the 10 s fingerprint check.
