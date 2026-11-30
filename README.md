# Safe Truck Route Planner (Weather-Aware Truck Routing)

**Hosted app:** https://safe-truck-route.onrender.com · **Walkthrough video:** https://www.loom.com/share/192e88618c8b4fe9b5a4bb1824352a46

> Hosted on Render's free tier: the first load can take about 60 s while the server wakes up. Please reload once.

A React + Django take-home for Spotter AI.

---

## 1. What it does

You enter an origin, a destination, a departure time, a load weight and a checkpoint interval (10, 25 or 50 miles). The app gets up to 3 truck routes from TomTom, checks the weather at every checkpoint at the time the truck will be there (including the driver's rest breaks), and gives each checkpoint a risk level from the brief's wind, rain, snow and load rules. It then ranks the routes in the brief's order and recommends one, with a one-line reason. The map shows all routes (each in its own color, with a label: drive time, Severe and High miles; click a line for its full summary), colored checkpoints with popups (ETA, weather, risk), and a weather heatmap of the trip corridor with a 0-48 hour slider.

<!-- TODO before submitting: save a screenshot (heatmap + route cards visible) as docs/screenshot.png,
     then move the image line below out of this comment.
![Screenshot](docs/screenshot.png)
-->

---

## 2. How it works

### Architecture

```
  Browser: React 19 + Vite + TypeScript
  MapLibre GL JS 6.19.0 (react-map-gl 8.1.3) --tiles--> OpenFreeMap "positron" (no key)
  Fallback only, after a 409 WEATHER_NEEDED: browserWeather.ts --GET--> Open-Meteo (no key)
        |
        |  same origin, relative URLs: /api/health/, /api/geocode/, /api/plan/
        |  (no CORS for our API, no keys in the browser)
        v
  Django 5.2 + DRF (one free Render web service with gunicorn; PythonAnywhere works too)
  The built React app is served from /static/ (WhiteNoise, or the PythonAnywhere static mapping);
  other non-API paths return index.html
        |
        |-- GET  /api/health/   -> {"ok": true}  (called on page load to wake the server, never throttled)
        |-- GET  /api/geocode/  -> tomtom.geocode() --> TomTom Geocoding (worldwide, cached 24 h, 30/min per IP)
        |-- POST /api/plan/     (10/min per IP) -> plan.build_plan():
        |       1. tomtom.calculate_routes()   --> TomTom Routing (truck, maxAlternatives=2, cached 1 h)
        |       2. alternatives.ensure_three() --> up to 3 extra TomTom calls via a waypoint (only if < 3 routes)
        |       3. plan.assemble_plan()        (pure: gets the routes and a series_for(points) function)
        |            checkpoints.sample_checkpoints()  every N miles, ETA from TomTom's progress data + rest breaks
        |            snap to the 0.25-degree grid (0.5 or 1.0 on very long trips)
        |                 --> weather.get_series() --> Open-Meteo (GET, 100 points per call)
        |                 (or the forecast the browser sent in "weather", see "Browser weather fallback")
        |            hour_pick.pick_values() + risk.classify() + route_stats() + rank_routes()
        |            heatmap.build_corridor_cells() --> weather.get_series() (only points not fetched yet;
        |                 bigger cells if the weather budget is short)
        |            heatmap.build_grid()      (cells x 49 hours, same classify())
        v
  Django cache (FileBasedCache in CACHE_DIR, shared by all worker processes)
     - TomTom routes:   1 hour
     - Weather series:  per grid point and UTC date, 1 hour
     - Geocode results: 24 hours
     - Our weather budget counters, our daily TomTom call counter and the DRF throttle counters
     - "om:blocked": a note that Open-Meteo refused us (60 s, or until the next UTC midnight)
```

The backend computes everything (routes, checkpoints, risk, ranking, and the heatmap risk for every hour). The frontend only draws it and swaps colors. The one exception is the browser weather fallback below: when the server cannot download the forecast, the browser downloads the raw numbers and sends them back, and the server still does all the work with them.

### Pipeline (one `POST /api/plan/`)

1. **Routes.** TomTom truck routing with `vehicleWeight` (15,000 kg tare + the load in kg), `routeType=fastest`, `maxAlternatives=2` and the departure time.
2. **3 routes with a fallback.** TomTom often returns only 2 routes. Then we ask for detours through a via point: first the straight-line midpoint between origin and destination, then that midpoint moved right and left. A detour is kept only if it overlaps every kept route by less than 80% and takes at most 1.5 times the fastest time. We never invent a route: if we still have fewer than 3, a warning says so.
3. **Checkpoints.** One every N miles (10, 25 or 50), from mile 0 to the destination. The driving time to each one comes from TomTom's `progress` data (travel time at points along the route), with a straight line between those points. The ETA adds the rest breaks one driver must take: 30 minutes after 8 hours of driving and 10 hours off after 11 hours.
4. **Weather grid.** Each checkpoint is snapped to a fixed 0.25-degree grid point. All routes share these points, so each one is fetched only once (at most 300 per plan), in batches of 100 from Open-Meteo. If a very long trip needs more than 300 points, the grid becomes 0.5 degrees (then 1.0), with a note, so every interval works on every US trip.
5. **Hour pick.** Wind is interpolated between the two hours around the ETA. Rain and snow come from the hour the truck is inside.
6. **Risk.** Values are rounded, each variable gets a level, the load rules raise the wind level, and the worst level wins.
7. **Route stats.** Each checkpoint stands for half the road to its neighbours. We add up miles per level and a distance-weighted average risk.
8. **Ranking.** No Travel routes last, then the brief's order. The first route is recommended, with a status and a reason.
9. **Heatmap.** Square cells cover a corridor about 100 km wide around the routes. Each cell gets a risk for every hour of a 49-hour window (hour 0 = now, or the departure hour when the departure is more than 48 h away), with the same rules and the user's load.

The full answer comes back as one JSON. The details of steps 4-9 are in [docs/risk-logic.md](docs/risk-logic.md).

### Browser weather fallback (only when the server cannot get the weather)

Open-Meteo's free limit is per IP address, and on free hosting many apps share the server's IP. When Open-Meteo refuses the server, the visitor's browser downloads the forecast instead, with its own IP quota:

```
  Browser                                Server                                Open-Meteo
  POST /api/plan/ ---------------------> routes, checkpoints, ETAs
                                         checkpoint weather --GET------------> 429 (or 5xx, timeout)
                  <-- 409 WEATHER_NEEDED (points, hours, Open-Meteo params)
  GET the forecast, 100 points per call, 2 calls at a time ------------------> 200 (visitor's own IP)
  POST /api/plan/ + "weather" ---------> same steps 1-9 with the browser's numbers
                  <-- 200 plan, "weather_source": "browser"
```

1. The server makes the plan as usual. If the checkpoint weather fails (Open-Meteo 429, 5xx or timeout, or our own weather budget), or Open-Meteo blocks the server (429) while it downloads the heatmap cells so the plan would have no heatmap, it answers HTTP 409 `WEATHER_NEEDED` with a `weather_request`: the weather points (the checkpoint grid points first, then the heatmap cell centers), the first hour (`start_unix`), the number of hours, and Open-Meteo's URL and query parameters (the same request the server makes).
2. The browser (`frontend/src/browserWeather.ts`) downloads exactly that, picks the asked hours by their time stamps, converts snowfall to inches if needed and sends the numbers as Open-Meteo gave them (not rounded: the server adds rain + showers first and rounds after that, so rounding in the browser could change a risk level). The page shows "Downloading the weather forecast in your browser...".
3. The browser sends the same plan body again, plus the `weather` field. The routes usually come from the 1-hour route cache, so the second request is fast. The server checks the numbers, then computes risk, ranking and the heatmap exactly as with its own weather. The page shows a small note that the browser downloaded the weather.

---

## 3. Decisions

The brief leaves some things open. These are the choices we made on purpose:

- **The interval is a user choice: 10, 25 or 50 miles.** 10 miles is the most accurate. At 50 miles a short storm can fall between two checkpoints.
- **Heatmap hour 0 = now.** The slider is forecast time from now, like a weather app. The departure hour is marked on the slider, and the slider starts there. When the departure is more than 48 hours away, a window from now would show nothing of the trip, so the window starts at the departure hour instead and the slider card says so.
- **Sustained wind is scored, gusts are only shown.** The brief's wind thresholds are for sustained wind. Scoring gusts would push many points to Severe or No Travel. The popup shows gusts as "not scored".
- **No Travel routes are ranked last.** The brief's ranking does not mention No Travel. Without this rule, a route with 50 No Travel miles and 0 Severe miles would beat a route with 5 Severe miles.
- **Missing data is shown as "No data" and sets "caution".** It is never counted as Low. The card shows the "No data" miles, the reason adds "N mi without forecast data.", and the average risk uses only known checkpoints.
- **Boundary rules.** The lower bound is included and the upper bound is excluded, so an exact boundary goes to the higher level (rain 0.25 in/hr is High). The exception: rain 1.00 in/hr and snow 3.0 in/hr stay Severe, because the brief says No Travel is "> 1.00" and "> 3.0". "Over 30,000 lb" means more than 30,000.
- **Round half up before classifying.** Wind to 0.1 mph, rain and snow to 0.01 in/hr, with `Decimal` (Python's `round(24.95, 1)` gives 24.9). The UI shows the same rounded numbers, so you never see "35.0 mph, Moderate".
- **Rain = rain + showers, snow = snowfall.** We do not use Open-Meteo's `precipitation`, because it also contains snow water.
- **Load rules use the load weight, not the total truck weight,** and they only raise the wind level.
- **ETAs include rest breaks for one driver** (US hours-of-service rules, simplified): a 30-minute break after 8 hours of driving and 10 hours off after 11 hours. Without them, a 47-hour trip would be checked 1-2 days too early. We leave out the 14-hour window (never reached first with these breaks) and the weekly limits. The card shows the drive time and the rest time; the ranking uses the drive time (with these rules a longer drive always means a later arrival, so the order is the same).

**Where we changed our first plan** (each one is implemented and tested):

1. **Via-waypoint fallback uses the straight-line midpoint first,** then that midpoint moved right and left (offset 12% of the straight-line distance, clamped to 40-120 km). At most 3 extra calls. Accepted if overlap < 80% with every kept route and time <= 1.5x the fastest. Why: points moved sideways from the fastest route's middle came back to the same highway (more than 80% overlap) on real Dallas-Denver answers. The midpoint gave a really different corridor (about 30% overlap).
2. **Average risk is shown and compared with 1 decimal (not 2).** Why: one checkpoint changing one level moves the average by about 0.03 on an 800-mile trip, so 2-decimal differences were sampling noise, and they let a 2-hour-slower detour win. With 1 decimal, the brief's step 4 (shortest time) decides when the risk is really the same.
3. **The heatmap allows up to 220 cells (not 150) before it switches to 1-degree cells.** Why: Dallas-Denver with 3 routes needs about 160 cells, and it should keep the sharper 0.5-degree cells.
4. **Weather series start yesterday at 00:00 UTC (`past_days=1`).** Why: a plan made just after UTC midnight still has the trip's start hour.
5. **Checkpoint `segment_miles` has 1 decimal,** like every other distance.
6. **The heatmap has four views: Risk, Wind, Rain and Snow.** In the Risk view, Low cells are a faint tint (opacity 0.08) and Moderate or worse are 0.5, so risky cells stand out. Why the other views: on a calm day every cell is Low and the Risk view is one flat color; the Wind, Rain and Snow views color each cell by its forecast value, with color steps at the brief's thresholds (wind 25/35/45/55 mph, rain 0.1/0.25/0.5/1 in/hr, snow 0.5/1/2/3 in/hr), so a darker color means a higher level. Switching views only changes the layer's paint; the values are already in each cell.
7. **Long trips are never refused for the 10 or 25 mile interval.** Our first version refused a trip that needed more than 300 weather points. A real Seattle-Miami plan at 10 miles was refused after 12 s of routing. Now the weather grid becomes 0.5 or 1.0 degrees for that plan (the checkpoints stay every 10 miles, each with its own ETA), and a note says so. Only a trip that needs more than 300 points even at 1.0 degree is refused, and no trip inside the US is that long.
8. **The heatmap gets bigger cells instead of disappearing when the weather budget is short.** On a real Seattle-Miami plan, the checkpoints and the heatmap together needed 445 points, more than our 400 per minute, so the heatmap was skipped. Now the heatmap tries 0.5, then 1.0, then 2.0-degree cells; bigger cells need fewer new weather points. Our budget check runs before any HTTP call, so a refused try costs nothing. Very long corridors also use 2-degree cells when 1.0 degree gives more than 220 cells.
9. **ETAs include rest breaks** (see above). Our first version used TomTom's non-stop driving time.
10. **Browser weather fallback.** Open-Meteo's free limit (10,000 requests a day, 600 a minute) is per IP address. On free hosting the server's outgoing IP is shared with many other apps, and both Render and PythonAnywhere answered HTTP 429 "Daily API request limit exceeded. Please try again tomorrow.", so every plan on the hosted app failed with "Weather service is busy" (HTTP 503). Now the browser downloads the forecast when the server cannot (see "Browser weather fallback" in section 2). Open-Meteo allows calls from browsers (it sends `Access-Control-Allow-Origin: *`).
    - **The server still decides everything:** routes, checkpoints, ETAs, which weather points and hours, risk, ranking and the heatmap. The browser only downloads the raw forecast and sends it back. The server finds the points with a dry run of the normal plan code that records every point asked for, so the list always matches what the plan will look up.
    - **Payload size:** one number per point, hour and variable (5 variables). Most plans need 51 hours (the heatmap's 49 hours plus the margins), also a trip 6 days ahead, because then the heatmap starts at the departure. A Dallas-Denver plan asks for about 230-280 points, about 330-400 KB of JSON. The most hours come from a departure 47-50 hours ahead (about 75-100 hours, Dallas-Denver about 750 KB); a very long trip at that time can reach about 2-3 MB. Django's upload limit is raised to 6 MB for this (`DATA_UPLOAD_MAX_MEMORY_SIZE`). A bigger body gets HTTP 413 `BAD_REQUEST` "The request is too large."
    - **Checks:** the server checks the `weather` field (`start_unix` a whole hour between 2 days ago and 10 days ahead, at most 264 hours and 1,000 points, one list per point with one value per hour, each value null or a number from 0 to 500). Bad data gives HTTP 400 on the field `weather`. Points the browser did not send show "No data", never Low. The browser's numbers are not cached on the server.
    - **Setting `WEATHER_SOURCE`** (in `.env`, default `auto`): `auto` = the server tries Open-Meteo first and asks the browser only when that fails; `server` = the old behaviour only (errors give 503 or 502, the server never asks the browser and ignores a `weather` field); `browser` = the server never downloads weather and always asks the browser. `FAKE_WEATHER=true` always wins.
    - **"om:blocked" memory:** after an Open-Meteo 429, the server reads its "reason" text and saves the cache key `om:blocked`: until the next UTC midnight + 60 s for the daily limit, otherwise for 60 s. While it is there, `auto` mode does not call Open-Meteo for new points (cached points are still used) and asks the browser at once, so a blocked server does not waste time on calls that will fail. In `auto` and `browser` mode there is no wait-and-retry after a 429; only `server` mode keeps the single retry after 2 s. Each 429 writes one warning line with the reason (no URL, no key).
    - **Throttle:** a fallback plan costs 2 requests, so the plan limit is 10 per minute per IP (it was 5).

---

## 4. Risk rules

| Condition | Low | Moderate | High | Severe | No Travel |
|---|---|---|---|---|---|
| Wind (mph, sustained) | < 25 | 25 to < 35 | 35 to < 45 | 45 to < 55 | >= 55 |
| Rain (in/hr) | < 0.10 | 0.10 to < 0.25 | 0.25 to < 0.50 | 0.50 to 1.00 | > 1.00 |
| Snow (in/hr) | < 0.5 | 0.5 to < 1.0 | 1.0 to < 2.0 | 2.0 to 3.0 | > 3.0 |

Load rules (wind only, they only raise the level):
- Wind >= 55 mph: No Travel for any load.
- Wind 45-54 mph and load over 30,000 lb: No Travel.
- Wind 35-44 mph and load over 40,000 lb: Severe.

Checkpoint risk = the worst of wind (after the load rules), rain and snow.

The full rules, the hour pick, segment miles and all test tables: **[docs/risk-logic.md](docs/risk-logic.md)**.

---

## 5. Route recommendation

Routes are sorted by these keys, in this order (smaller is better):

1. Routes with any No Travel miles go last (and among them, fewer No Travel miles first).
2. Fewest Severe miles (compared at 0.1 mile).
3. Fewest High miles (compared at 0.1 mile).
4. Lowest average risk (compared at 1 decimal).
5. Shortest travel time.

The first route is recommended. Its **status** is:
- `no_safe_route`: it has No Travel miles, so every route has them. The banner says "No safe route: every route has No Travel miles. Consider another departure time."
- `caution`: it has High, Severe or "No data" miles.
- `ok`: anything else.

The **reason** names the first key where the recommended route beats the rank-2 route. Two real examples from the code's tests:
- "Same Severe and High miles and the same average risk (0.1); fastest (11 h 50 min vs 13 h 49 min)." (numbers from a real Dallas-Denver plan, where both averages are 0.1)
- "Fewest Severe miles (0.0 vs 10.0)."

Because the average is compared at 1 decimal, a route with a few more Moderate miles can still win on time when both averages round to the same number (for example 10 Moderate miles vs 0 on a 400-mile trip are both 0.0). The reason text then says exactly what is equal (Severe miles, High miles and the 1-decimal average), and the cards show the Moderate miles, so the driver can check.

---

## 6. APIs and why

| Part | Choice | Why |
|---|---|---|
| Routing + geocoding | TomTom | Real truck mode with `vehicleWeight`, alternative routes, a `progress` array for ETAs, free tier without a card |
| Weather | Open-Meteo | No key, many points in one GET, returns mph and inches directly, hourly data |
| Map | MapLibre GL JS 6.19.0 + react-map-gl 8.1.3 | WebGL layers and feature-state, so the map stays smooth |
| Basemap | OpenFreeMap (positron) | No key, no signup |
| Hosting | Render free web service (PythonAnywhere free web app as an alternative) | One app: Django serves the API and the built React app. One URL, no CORS. A one-click Blueprint deploy from `render.yaml`. PythonAnywhere's free plan does not sleep, and the guide in `docs/` sets it up |

Rejected:
- OpenRouteService: alternative routes are capped at 100 km.
- Mapbox: no truck profile, and a card is needed.
- HERE: a card is needed.
- GraphHopper free: non-commercial only, no truck profile.
- OSRM demo: car only.
- OpenWeather One Call: a card is needed, and only 48 hours.
- Tomorrow.io: only 25 requests an hour.
- NWS: 2 requests per point, and units in text.

### Our plan endpoint: `POST /api/plan/`

Body: `origin` and `destination` (`{label, lat, lon}`), `departure_iso`, `load_lb`, `interval_miles`, and the optional `weather` (only sent by the browser after a 409, see below).

The plan response has a top-level field **`weather_source`**: `"server"` (the server downloaded the forecast), `"browser"` (the browser sent it) or `"synthetic"` (`FAKE_WEATHER=true` and the sample plan).

Errors always have one shape: `{"error": {"code", "message", "retry_after_s"?, "field"?, "weather_request"?}}`. The main codes: `VALIDATION_ERROR` (400), `NO_ROUTE` (422), `RATE_LIMITED` (429 for our own throttle, 503 when TomTom or Open-Meteo is busy), `UPSTREAM_ERROR` (502), `WEATHER_NEEDED` (409), `BAD_REQUEST` (413 for a body over 6 MB), `INTERNAL` (500).

**409 `WEATHER_NEEDED`** has one extra key, `weather_request`:

```json
{"error": {"code": "WEATHER_NEEDED",
  "message": "The server's shared weather quota is used up. Your browser will download the forecast.",
  "weather_request": {
    "points": [[32.75, -97.0], ...],
    "start_unix": 1764432000,
    "hours": 51,
    "open_meteo": {"url": "https://api.open-meteo.com/v1/forecast", "params": {...}, "chunk_size": 100}}}}
```

- `points`: unique weather points, the checkpoint grid points first, then the heatmap cell centers.
- `start_unix` and `hours`: the hours to send back, from the earliest heatmap hour or checkpoint ETA minus 1 hour to the latest one plus 2 hours (the second request comes a few seconds later, and "now" may move into the next hour), kept inside the 264 hours Open-Meteo returns. For a departure 49-50 hours ahead, the heatmap of the second request can start "now" instead of at the departure (when the hour turns in between), so the hours also cover the heatmap of a "now" one hour later.
- `params`: the same query the server uses (section 5 of [docs/risk-logic.md](docs/risk-logic.md)). The browser adds `latitude` and `longitude` as comma lists, `chunk_size` points per call.

**The `weather` field** of the second request:

```json
"weather": {"start_unix": 1764432000, "hours": 51, "points": [[32.75, -97.0], ...],
            "wind": [[12.3, 11.8, ...], ...], "gust": [...], "rain": [...], "showers": [...], "snow": [...]}
```

One inner list per point (in the same order as `points`), one value per hour (mph or in/hr as Open-Meteo gave them, not rounded, or `null` when Open-Meteo has no value for that hour or the value is not a number from 0 to 500).

---

## 7. Assumptions and limits

- **Truck weight.** We add an assumed tare weight of 15,000 kg to the load, and send the total to TomTom as `vehicleWeight`. The risk rules use only the load weight.
- **ETAs** come from TomTom's driving time plus simple rest breaks for one driver (30 min after 8 h of driving, 10 h off after 11 h). They do not include fuel stops, the 14-hour window, weekly hour limits or team drivers.
- **Forecasts are predictions.** Weather is taken at 0.25-degree grid points (about 28 km apart), not at the exact checkpoint, so a checkpoint's weather point can be up to about 11 miles away, and two neighbouring 10-mile checkpoints can share one point. This keeps a plan inside the free weather limit (300 points) and lets all routes, intervals and the heatmap share one cache. The 10-mile interval still gives each checkpoint its own ETA. Very long trips use a 0.5 or 1.0-degree grid (with a note).
- **Departures** can be up to 7 days ahead (the forecast limit). A departure within the next 2 minutes, or up to 1 hour in the past, is treated as "depart now".
- **Worldwide places.** Place search is not limited to one country (TomTom truck routing and Open-Meteo work in the US, India, Europe and elsewhere). The brief's thresholds stay in mph and inches, and the rest breaks follow the US rule for one driver. Routing quality depends on TomTom's truck data in that country.
- **Fallback detour routes.** When TomTom returns fewer than 3 routes, the extra routes are detours through a via point, and a note says which route is a detour.
- **Open-Meteo free tier** is used for this evaluation (a paid key would be used in production). Its limits are per IP, and on shared hosting other apps share that IP. When the server is refused, the browser downloads the forecast with the visitor's own IP (`WEATHER_SOURCE=auto`, see Decisions item 10). If the visitor's network is over the limit too, the page says "The weather service limit is used up for your network too.", with a 60-second countdown unless it is the daily limit. With `WEATHER_SOURCE=server` the app works as before: "Try again in N s" with a countdown.
- **Our own limits.** 10 plan requests per minute per visitor (per IP; a plan with the browser weather fallback uses 2), 30 place searches per minute. At most 2,000 TomTom calls per day for the whole app (TomTom's free tier allows 2,500), so one visitor cannot use up the quota during the review. Our own weather budget stays under Open-Meteo's limits: 400 points per minute, 4,000 per hour, 8,000 per day.
- **Long trips.** A plan may use at most 300 weather grid points for its checkpoints. A longer trip uses a coarser weather grid (0.5 or 1.0 degree) and gets a note.
- **Heatmap.** If its weather does not fit in the budget, it uses bigger cells (with a note). If it still cannot be fetched, the plan is shown without the heatmap, with a note.

---

## 8. Performance notes

The UI is 40% of the grade, so the map is built to stay smooth:

- **Everything on the map is a GL layer** (routes, checkpoints, end points, heatmap cells). No DOM markers.
- **The slider does not re-render the map.** `MapView` is wrapped in `React.memo` and does not get the hour. The slider writes the hour into a ref and asks for one `requestAnimationFrame`. In that frame, a loop calls `map.setFeatureState()` with each cell's risk, wind, rain and snow for that hour, and the fill layer reads the value of the chosen view (Risk, Wind, Rain or Snow) from the feature-state. Switching the view calls `setPaintProperty` once. There is no `setData`, no React render of the map and no network request while the slider moves or plays. Only the small slider card re-renders, for its label.
- **The hover tooltip** on heatmap cells reads the values that are already in memory and writes them straight into its DOM element, so moving the mouse re-renders nothing.
- **One request per plan** (two, plus the Open-Meteo downloads, when the browser weather fallback is used). Routes, checkpoints, risk and the heatmap for all 49 hours come back in one JSON. Route lines are simplified before sending (points at least 500 m apart, at most 2,000 per route) and coordinates have 5 decimals. The JSON is gzipped (a 10-mile Dallas-Denver plan is about 320 KB raw and about 60 KB gzipped).
- **Caching:** routes 1 hour, weather 1 hour (per grid point, shared by all routes, intervals and slider hours), geocode 24 hours. The heatmap only fetches grid points that the checkpoints did not already fetch.
- **Place search** waits 400 ms after the last key press and cancels the previous request.
- **MapLibre is in its own JavaScript chunk.** It changes less often than our code. Vite puts a content hash in every JS and CSS file name, so a new deploy never reuses an old file name. On Render and on local `DEBUG=False` runs, WhiteNoise sends those files with "cache for a year, immutable", so the browser keeps MapLibre between visits and deploys. On PythonAnywhere the `/static/` mapping serves the files before Django sees the request, so they get PythonAnywhere's own default cache headers instead.
- **Via-waypoint calls run one after another, on purpose.** The first candidate (the midpoint) was accepted on our real Dallas-Denver tests, so usually only 1 extra call is made. Parallel calls would always make 3 calls and use more of the TomTom quota for little gain.
- **The server wakes early.** The page calls `/api/health/` on load, so a sleeping free server (Render) starts while you type.

A real uncached plan from Dallas to Denver (real TomTom and Open-Meteo, 3 routes) took about 10.6 s, with 161 heatmap cells at 0.5 degree.

Known limit: Django's file cache looks through its whole folder on every write, and a plan writes one entry per weather point (up to about 500). With a few hundred cache files this costs about 0.5 s of a 10 s plan. On Render the cache folder is in `/tmp`, which starts empty after each restart, so it stays small. On PythonAnywhere the folder is kept across restarts; Django's file cache removes old entries itself (at most 20,000 files), and the folder can be deleted at any time. A bigger app would use Redis.

---

## 9. Local setup

You need Python 3.13, Node 22 or newer, and a free TomTom API key (developer.tomtom.com, no card).

**Backend (Git Bash on Windows):**
```bash
py -3.13 -m venv .venv
source .venv/Scripts/activate
pip install -r requirements-dev.txt
cp .env.example .env          # then put your TomTom key in TOMTOM_API_KEY
cd backend
python manage.py migrate      # only creates an empty SQLite file; the app stores no data
python manage.py runserver    # http://127.0.0.1:8000
```

**Backend (macOS / Linux):** the same, but create and activate the venv with:
```bash
python3.13 -m venv .venv
source .venv/bin/activate
```

**Frontend (a second terminal):**
```bash
cd frontend
npm install
npm run dev                   # http://localhost:5173, forwards /api to Django on port 8000
```

Open http://localhost:5173.

**Weather source:** `.env.example` has `WEATHER_SOURCE=auto` (the server downloads the forecast and asks the browser only when Open-Meteo refuses). Set `WEATHER_SOURCE=browser` to try the browser fallback on every plan, or `WEATHER_SOURCE=server` for the old behaviour only. Any other value stops Django at start-up with an error. The tests always use `auto` (`settings_test.py`), whatever the local `.env` says.

**UI work without weather quota:**
- Set `FAKE_WEATHER=true` in `.env` to use synthetic weather (no Open-Meteo calls, no quota). Routes still come from TomTom, so the key is still needed. The app shows a yellow "Synthetic weather (dev mode)" banner.
- In `npm run dev`, a "Load sample plan" button loads a saved Dallas-Denver plan with synthetic weather. It needs no TomTom key and no running backend (the map tiles still need internet). `scripts/make_sample_plan.py` rebuilds that file.

**Helper scripts** (run from the repo root with the venv's Python):
- `scripts/try_plan.py`: posts a plan to the local or hosted app and prints a summary, including the weather source (`--base-url`, `--origin`, `--dest`, `--load`, `--interval`, `--depart`). If the app answers 409 `WEATHER_NEEDED`, the script downloads the forecast itself, like the browser, posts again and prints "Weather: fetched by this script (server asked for it)". Also useful to warm the cache before a demo and to test the hosted app.
- `scripts/smoke_tomtom.py` and `scripts/smoke_openmeteo.py`: the day-1 checks of the real APIs. They save the test fixtures.
- `scripts/make_sample_plan.py`: writes `frontend/src/dev/samplePlan.json`.
- `scripts/deploy_pythonanywhere.py`: builds the React app, uploads it to PythonAnywhere and reloads the site (see section 11).

---

## 10. Tests

```bash
cd backend
../.venv/Scripts/python -m pytest -q     # Windows (Git Bash)
pytest -q                                # macOS / Linux, with the venv active
```

**574 tests.** They make no network calls: TomTom and Open-Meteo are replaced by fakes or saved real responses, and the test settings use an in-memory cache and a fake key.

| File | What it covers |
|---|---|
| `test_risk.py` | Every threshold and boundary, load rules, limiting factor, half-up rounding, no data, segment miles, route stats, `format_duration` |
| `test_ranking.py` | Ranking order, No Travel last, rounding before comparing, status values, every reason text |
| `test_checkpoints.py` | Checkpoint placement, the 0.1-mile drop rule, ETAs from TomTom progress (sparse or full), rest breaks |
| `test_weather.py` | Hour pick (ceil hour for rain and snow, wind interpolation), Open-Meteo client, batching, cache, our weather budget, past-day series, the 429 retry and the "om:blocked" memory |
| `test_heatmap.py` | Corridor cells, 0.5 / 1.0 / 2.0 degree sizes, Dallas-Denver keeps 0.5, 49-hour grid, window start, departure offset, same risk as checkpoints |
| `test_plan.py` | The whole plan JSON from real fixture routes and fake weather, rest breaks, warnings, coarser weather grid on long trips, heatmap with a short weather budget, heatmap failures |
| `test_alternatives.py` | Via points, overlap check, 1.5x time limit, fallback errors do not fail the plan |
| `test_tomtom.py` | Route and geocode parsing, via legs, request parameters, cache keys, error handling, the key never leaks, the daily call cap |
| `test_api.py` | The 3 endpoints, input validation, error codes and JSON shape, throttling, gzip, the React app catch-all, immutable asset caching |
| `test_weather_fallback.py` | The browser weather fallback: 409 `WEATHER_NEEDED` and its `weather_request` (points, hours window), the second request with `weather`, missing points are "No data", nothing cached, `WEATHER_SOURCE` auto / server / browser, `FAKE_WEATHER` wins, a heatmap 429 also falls back, the browser's weather gives the same plan as the server's (also when the hour turns before the second request), `weather` validation (huge numbers too), the 6 MB body limit (413), deeply nested JSON (400), the `try_plan.py` helpers |
| `test_geo.py` | Haversine, bearing, offsets, interpolation, line simplification, grid snapping |
| `test_fake_weather.py` | The synthetic weather used in dev mode |
| `test_log_filters.py` | `key=...` is masked in logs |
| `test_purity.py` | The pure modules do not import Django or `requests` |
| `test_deploy_script.py` | The PythonAnywhere deploy script: file list, server paths, URLs, prune, `--setup`, errors (401, 404, network), the token never printed, `--dry-run` makes no HTTP calls |

Frontend checks (TypeScript strict build and ESLint; there are no frontend unit tests):
```bash
cd frontend
npm run build && npm run lint
```

---

## 11. Deploy

### Render (main host)

1. Push the repo to GitHub.
2. In Render, choose **New > Blueprint** and pick the repo. Render reads `render.yaml`: one free Python web service. It builds with `bash build.sh` (build the React app, install Python packages, `collectstatic`, `migrate`) and starts gunicorn with 2 workers. The health check is `/api/health/`.
3. `render.yaml` already sets `SECRET_KEY` (generated), `DEBUG=False`, `NODE_VERSION=22`, `FAKE_WEATHER=false`, `WEATHER_SOURCE=browser` and `CACHE_DIR=/tmp/strc-cache`. We use `browser` on Render because Open-Meteo answered 429 (daily limit) to Render's shared IP: with `browser` the server skips that doomed attempt and the visitor's browser downloads the forecast at once, which saves about 2-3 s per fresh plan (see Decisions item 10). `auto` also works, it just tries the server first.
4. Set **`TOMTOM_API_KEY` in the Render dashboard only** (Render asks for it because it is `sync: false`). Never put the key in the repo.
5. Deploy. The Render host name is added to `ALLOWED_HOSTS` automatically.
6. Optional: warm the cache before a demo with `scripts/try_plan.py --base-url https://<your-app>.onrender.com`.

Render's free tier sleeps after about 15 minutes without traffic, so the first load after a pause can take about 60 s. During the review, the GitHub Actions workflow `.github/workflows/keep-warm.yml` calls `/api/health/` every 10 minutes to keep it awake (GitHub may start a run a few minutes late, so a rare wake-up can still happen). Disable it in the Actions tab when the review is over.

### PythonAnywhere (alternative: free, does not sleep)

Step by step, with every command and Web tab click: **[docs/deploy-pythonanywhere.md](docs/deploy-pythonanywhere.md)**.

In short:
1. In a PythonAnywhere Bash console: `git clone`, make a Python 3.13 virtualenv, `pip install -r requirements.txt`, write the server `.env` (`DEBUG=False`, a new `SECRET_KEY`, `ALLOWED_HOSTS=<username>.pythonanywhere.com`, the TomTom key, `WEATHER_SOURCE=browser`), `migrate`.
2. On the Web tab: a manual-configuration web app, the virtualenv, the WSGI file from [`deploy/pythonanywhere_wsgi.py`](deploy/pythonanywhere_wsgi.py), the static mapping `/static/` -> `backend/staticfiles`, Force HTTPS. (`scripts/deploy_pythonanywhere.py --setup` can do this part through the API.)
3. On your computer: `.venv/Scripts/python scripts/deploy_pythonanywhere.py` builds the React app, uploads `frontend/dist` into `backend/staticfiles` on the server, reloads the site and checks it. It reads `PA_USERNAME` and `PA_API_TOKEN` from the local `.env`.
4. Updates: the same command; after backend changes, first `git pull` in a PythonAnywhere console.

**Weather on PythonAnywhere: use `WEATHER_SOURCE=browser`.** Free accounts go out through a shared proxy, and its IP is usually over Open-Meteo's daily limit, so every server attempt would fail anyway. With `browser`, the server never calls Open-Meteo and the visitor's browser downloads the forecast at once (no failed call first). The guide shows how to add the line to an existing server `.env`.

The free web app must be extended about once a month (Web tab > **Run until 1 month from today**), or it stops. Free limits: 1 web worker (one request at a time), 512 MB disk.

**Local production-like run** (`DEBUG=False`): after every `npm run build`, run `python manage.py collectstatic --no-input` and restart the server. WhiteNoise only knows the files that were in `backend/staticfiles` when the server started, and the page is read from there too.

---

## 12. Project structure

```
.
├── backend/
│   ├── config/                 Django settings (settings.py, settings_test.py), urls, wsgi
│   ├── planner/
│   │   ├── services/
│   │   │   ├── tomtom.py        TomTom routing + geocoding client
│   │   │   ├── alternatives.py  via-waypoint fallback (3 routes)
│   │   │   ├── checkpoints.py   checkpoints every N miles + ETAs with rest breaks (pure)
│   │   │   ├── geo.py           distance, bearing, snapping, simplify (pure)
│   │   │   ├── weather.py       Open-Meteo client, cache, weather budget, 429 memory
│   │   │   ├── hour_pick.py     weather values at an ETA (pure)
│   │   │   ├── risk.py          risk rules, stats, ranking, reason text (pure)
│   │   │   ├── heatmap.py       corridor cells + 49-hour risk grid (pure)
│   │   │   ├── plan.py          builds the full plan response (and the browser's weather request)
│   │   │   ├── fake_weather.py  synthetic weather for dev mode
│   │   │   └── timeutil.py      UTC time formatting (pure)
│   │   ├── tests/               pytest tests + fixtures (saved real API answers)
│   │   ├── views.py, urls.py    health, geocode, plan endpoints
│   │   ├── serializers.py       input validation
│   │   ├── errors.py            error classes + one JSON error shape
│   │   ├── parsers.py           JSON parser: too deeply nested JSON is a 400
│   │   └── log_filters.py       masks key=... in logs
│   ├── manage.py
│   └── pytest.ini
├── frontend/
│   ├── src/
│   │   ├── components/          MapView, TimeSlider, TripForm, PlaceInput, RouteCards,
│   │   │                        CheckpointPopup, RoutePopup, StatusBanner, Legend
│   │   ├── hooks/               useHeatmapHour (slider recolor), useCellTooltip
│   │   ├── dev/samplePlan.json  sample plan with synthetic weather (dev only)
│   │   ├── App.tsx, api.ts, browserWeather.ts, types.ts, mapData.ts, riskColors.ts, ...
│   │   └── main.tsx
│   └── package.json, vite.config.ts
├── docs/
│   ├── risk-logic.md            the risk rules, ranking and test tables
│   └── deploy-pythonanywhere.md the PythonAnywhere deploy guide
├── deploy/
│   └── pythonanywhere_wsgi.py   WSGI file template for PythonAnywhere
├── scripts/                     try_plan.py, smoke_tomtom.py, smoke_openmeteo.py, make_sample_plan.py,
│                                deploy_pythonanywhere.py
├── build.sh, render.yaml        Render build and Blueprint
├── requirements.txt, requirements-dev.txt, .python-version
└── .env.example                 settings template (no real keys)
```

---

## 13. Use of AI

I used Claude (an AI assistant) to research APIs and draft the plan and risk-rule spec, which I reviewed and edited. I then built the app with Claude Code in small steps, reviewed every diff, ran the tests after each step, and checked the risk and ranking logic by hand. I can explain all of the code.

---

## 14. Attribution

Map © OpenFreeMap, © OpenMapTiles, © OpenStreetMap contributors. Weather data by Open-Meteo.com (CC BY 4.0). Routing and geocoding by TomTom.
