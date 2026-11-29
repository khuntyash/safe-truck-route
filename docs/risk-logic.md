# Risk logic

This page explains exactly how the app turns weather and load weight into a risk level, how it adds up risk per route, and how it picks the recommended route. Each decision has a short "why".

The rules live in these backend files:

| File | What it does |
|---|---|
| `backend/planner/services/risk.py` | Levels, thresholds, load rules, `classify()`, segment miles, route stats, ranking, status and reason text |
| `backend/planner/services/hour_pick.py` | Picks the weather values at the truck's ETA from an hourly series |
| `backend/planner/services/checkpoints.py` | Places checkpoints every N miles and finds the ETA at each one (with rest breaks) |
| `backend/planner/services/heatmap.py` | Corridor cells and the risk of every cell for hours 0-48 |

All four are pure Python: no Django and no network (`test_purity.py` checks this). Every table at the end of this page is a real test.

---

## 1. Purpose

For each checkpoint we turn three weather numbers (wind in mph, rain in in/hr, snow in in/hr) and the load weight (lb) into one risk level. Then we add these up into route stats and rank the routes in the brief's order.

---

## 2. Risk scale

| Level | Number | Color |
|---|---|---|
| Low | 0 | green `#2e9e4f` |
| Moderate | 1 | yellow `#e3c014` |
| High | 2 | orange `#f08c00` |
| Severe | 3 | red `#d62828` |
| No Travel | 4 | purple `#6a1b9a` |
| No data | `null` in the API (`-1` inside heatmap arrays) | gray `#9e9e9e` |

- In Python the levels are an `IntEnum`, so `max()` and `>=` work directly.
- All colors come from one file, `frontend/src/riskColors.ts`.
- On the heatmap, Low cells are drawn very light (opacity 0.15), Moderate and worse at 0.45, and "No data" cells are transparent. Why: with one opacity for every level, the many Low cells hid the few risky ones.

---

## 3. Thresholds with exact intervals

The general rule is **half-open intervals `[low, high)`**: the lower bound is included and the upper bound is excluded. There is one exception: the brief writes "> 1.00" (rain) and "> 3.0" (snow) for No Travel, so the top of Severe is **closed** for rain and snow.

### Wind (mph, sustained)
| Level | Interval | Brief text |
|---|---|---|
| Low | `w < 25` | <25 |
| Moderate | `25 <= w < 35` | 25-34 |
| High | `35 <= w < 45` | 35-44 |
| Severe | `45 <= w < 55` | 45-54 |
| No Travel | `w >= 55` | >=55 |

### Rain (in/hr)
| Level | Interval | Brief text |
|---|---|---|
| Low | `r < 0.10` | <0.10 |
| Moderate | `0.10 <= r < 0.25` | 0.10-0.25 |
| High | `0.25 <= r < 0.50` | 0.25-0.50 |
| Severe | `0.50 <= r <= 1.00` | 0.50-1.00 |
| No Travel | `r > 1.00` | >1.00 |

### Snow (in/hr)
| Level | Interval | Brief text |
|---|---|---|
| Low | `s < 0.5` | <0.5 |
| Moderate | `0.5 <= s < 1.0` | 0.5-1.0 |
| High | `1.0 <= s < 2.0` | 1.0-2.0 |
| Severe | `2.0 <= s <= 3.0` | 2.0-3.0 |
| No Travel | `s > 3.0` | >3.0 |

The code is a plain chain of `if` statements. This is the same logic as `risk.py`, with the named constants replaced by their numbers:

```python
def wind_level(mph):
    if mph < 25: return Level.LOW
    if mph < 35: return Level.MODERATE
    if mph < 45: return Level.HIGH
    if mph < 55: return Level.SEVERE
    return Level.NO_TRAVEL

def rain_level(in_hr):
    if in_hr < 0.10: return Level.LOW
    if in_hr < 0.25: return Level.MODERATE
    if in_hr < 0.50: return Level.HIGH
    if in_hr <= 1.00: return Level.SEVERE      # 1.00 is still Severe
    return Level.NO_TRAVEL

def snow_level(in_hr):
    if in_hr < 0.5: return Level.LOW
    if in_hr < 1.0: return Level.MODERATE
    if in_hr < 2.0: return Level.HIGH
    if in_hr <= 3.0: return Level.SEVERE       # 3.0 is still Severe
    return Level.NO_TRAVEL
```

---

## 4. Boundary decisions and why

1. **Shared boundaries go to the higher level.** The brief writes rain "0.10-0.25" as Moderate and "0.25-0.50" as High, so 0.25 appears in both. We use `[low, high)`, so **exactly 0.25 is High**. Why: a boundary value should take the safer (higher) level, and one rule used everywhere is easy to test and explain. The same goes for rain 0.10 (Moderate), rain 0.50 (Severe), snow 0.5 (Moderate), snow 1.0 (High) and snow 2.0 (Severe).
2. **The top of Severe is closed for rain and snow.** The brief says No Travel is "> 1.00" in/hr rain and "> 3.0" in/hr snow. So **exactly 1.00 rain is Severe** and **exactly 3.0 snow is Severe**. Why: the brief's explicit ">" is stronger than our general rule.
3. **Wind ranges are whole numbers in the brief, but the data has decimals.** "25-34" really means `[25, 35)`, so 34.9 mph is Moderate. Why: otherwise 34.5 would fall into a gap between 34 and 35. The brief's own "<25" and ">=55" match `[low, high)`.
4. **Round first (true half up), then classify, and show the same number.**
   - Wind is rounded to 1 decimal. Rain (after adding rain + showers) and snow are rounded to 2 decimals.
   - We use a small helper, not Python's `round()`:
     ```python
     from decimal import Decimal, ROUND_HALF_UP

     def round_half_up(x: float, places: int) -> float:
         step = Decimal(1).scaleb(-places)          # 0.1 or 0.01
         return float(Decimal(str(x)).quantize(step, rounding=ROUND_HALF_UP))
     ```
   - Why not `round()`: it works on the binary float, so `round(24.95, 1)` gives 24.9, not 25.0. `Decimal(str(x))` uses the number as it is written, so 24.95 becomes 25.0, as a person expects.
   - The UI shows the same rounded value that was classified. Why: it removes float noise (for example `0.1 + 0.2 = 0.30000000000000004`), and a reviewer never sees "35.0 mph, Moderate".
   - Examples: interpolated wind 34.96 becomes 35.0, which is High. Raw wind 24.95 becomes 25.0, which is Moderate. Raw rain 0.245 becomes 0.25, which is High.

---

## 5. Inputs per checkpoint (which weather values)

**Weather point.** The checkpoint is snapped to the nearest point of a fixed 0.25-degree grid (about 28 km). All routes, all intervals and the heatmap share these grid points, so one forecast per grid point is fetched and cached.

- **Limit:** one plan may use at most 300 grid points for its checkpoints (the free weather tier). If the 0.25-degree grid needs more, the plan uses the 0.5-degree grid, then the 1.0-degree grid (`plan.choose_weather_grid`), and a warning says so ("Long trip: weather points are 0.5 degrees apart (about 56 km) instead of 0.25, ..."). The checkpoints themselves stay every N miles, each with its own ETA. 0.5 and 1.0 are multiples of 0.25, so the cache is shared. Only a trip that needs more than 300 points even at 1.0 degree is refused (HTTP 400 on `interval_miles`); no trip inside the US is that long.
- **Trade-off:** a checkpoint's weather point can be up to about 11 miles away (half the diagonal of a 0.25-degree cell), and at the 10-mile interval two neighbouring checkpoints often share one weather point. So the 10-mile interval mostly adds ETA detail, not spatial detail. A finer grid (for example 0.1 degree for 10 miles) would give each checkpoint its own point, but it would need about twice as many points per plan, share almost none of them with the heatmap cells, and push normal plans like Dallas-Denver over our 400-points-per-minute weather budget. For a free-tier demo we chose one shared 0.25-degree grid.

**Open-Meteo request** (one GET for up to 100 points):

| Parameter | Value |
|---|---|
| `hourly` | `wind_speed_10m,wind_gusts_10m,rain,showers,snowfall` |
| `wind_speed_unit` | `mph` |
| `precipitation_unit` | `inch` |
| `timezone` | `UTC` |
| `timeformat` | `unixtime` |
| `forecast_days` | `10` |
| `past_days` | `1` |

`past_days=1` makes every series start at yesterday 00:00 UTC (264 hourly values). Why: Open-Meteo's "today" is the UTC date. A plan made at 23:59:57 UTC can fetch its weather at 00:00:02, when "today" is already the next day; without the past day, the first checkpoint and heatmap hour 0 would be "No data".

**Browser weather fallback.** When Open-Meteo refuses the server (HTTP 429, 5xx or a timeout, or our own budget is full) and `WEATHER_SOURCE` is `auto`, or always when it is `browser`, the server answers 409 `WEATHER_NEEDED` with this same request (URL, parameters, 100 points per call), the list of weather points and the hours it needs. The visitor's browser downloads it and sends the numbers back in the `weather` field, one value per point and hour, as Open-Meteo gave them (not rounded, so the rounding of section 4 happens only once, after rain + showers are added, exactly as with the server's own weather). The server then runs exactly the same steps as below (hour pick, risk, route stats, ranking, heatmap) on those numbers. The browser only downloads; it decides nothing. A point the browser did not send is "No data", never Low. See README section 2 ("Browser weather fallback") and Decisions item 10.

**Which field feeds which risk input:**

| Risk input | Open-Meteo field | Why |
|---|---|---|
| wind mph | `wind_speed_10m` (an instant value at the hour) | The brief's thresholds are for sustained wind. Gusts (`wind_gusts_10m`) would push many points to Severe or No Travel. Gusts are shown in the popup as "not scored". |
| rain in/hr | `rain + showers` (each is a total over the preceding hour, in inches, so it equals in/hr) | We do NOT use `precipitation`: it also includes snow water, which would count snow twice. |
| snow in/hr | `snowfall` (a total over the preceding hour) | We check `hourly_units.snowfall`. If it is not `"inch"`, we divide by 2.54 (cm to inch). |

**Hour pick** (`hour_pick.pick_values`, all times in UTC epoch seconds):
```
h_floor = eta // 3600 * 3600
h_ceil  = h_floor if eta % 3600 == 0 else h_floor + 3600
rain = rain[h_ceil] + showers[h_ceil]          # the hour the truck is inside
snow = snowfall[h_ceil]
wind = wind[h_floor] + (wind[h_ceil] - wind[h_floor]) * (eta - h_floor) / 3600
```
- Why ceil for rain and snow: the value labelled 14:00 covers 13:00-14:00. A truck at 13:20 is inside that hour.
- Why interpolate wind: wind is an instant value, so a straight line between the two hours is the honest estimate. Gust is interpolated the same way, for display only.
- An ETA exactly on the hour uses that hour only.
- The ETA is rounded to a whole second first, and the same moment is shown as the checkpoint's ETA, so the shown time always matches the weather.
- The ETA includes the driver's rest breaks (section 14), so on a long trip the later checkpoints are checked at the time the truck really gets there.
- The interpolation and `rain + showers` use `Decimal`. Why: in floats, `15.1 + (34.8 - 15.1) * 0.5` is `24.949999999999996`, which rounds to 24.9 (Low), but the true value 24.95 rounds to 25.0 (Moderate).

**No data:**
- If a needed hour is missing from the series, or a needed value (wind, rain, showers or snow) is `null`, the checkpoint is **unknown**: `risk = null`, `no_data = true`, shown as "No data".
- A missing gust does not make the checkpoint unknown, because gust is not scored.
- Why: unknown is not the same as safe. We never invent a value, and we never classify with only part of the data, because that could hide a dangerous variable.

---

## 6. Load rules (they apply to wind only)

| Rule | Condition | Result |
|---|---|---|
| L1 | `wind >= 55` (any load) | No Travel |
| L2 | `45 <= wind < 55` AND `load_lb > 30,000` | No Travel |
| L3 | `35 <= wind < 45` AND `load_lb > 40,000` | Severe |

- "Over 30,000 lb" is strictly greater: **exactly 30,000 lb does not trigger L2**. The same goes for exactly 40,000 lb and L3.
- **Load rules only raise the level, never lower it:** `wind_after_load = max(wind_level(w), rule_result)`.
- L1 is already covered by the wind table. We still report its text, so the popup can explain it.
- A load between 30,000 and 40,000 lb with wind 35-44 gets no change (High stays High).
- Load rules never change the rain or snow levels.
- The load used is the user's **load weight** in lb, not the total vehicle weight we send to TomTom.

```python
def apply_load_rules(wind_mph, base, load_lb):
    if wind_mph >= 55:
        return Level.NO_TRAVEL, "Wind 55+ mph: No Travel for any load"
    if 45 <= wind_mph < 55 and load_lb > 30_000:
        return max(base, Level.NO_TRAVEL), "Wind 45-54 mph with load over 30,000 lb: No Travel"
    if 35 <= wind_mph < 45 and load_lb > 40_000:
        return max(base, Level.SEVERE), "Wind 35-44 mph with load over 40,000 lb: Severe"
    return base, None
```

---

## 7. Checkpoint risk and limiting factor

```
checkpoint_level = max(wind_after_load, rain_level, snow_level)
```
- `limiting` = the variables whose level equals `checkpoint_level`, in the order `["wind", "snow", "rain"]`. It is empty when the level is Low. The popup shows it as "limited by snow + rain".
- `load_rule` = the rule text when L1, L2 or L3 applied, otherwise `null`. The popup shows it as "Load rule: ...".

Why max: the brief gives one table per variable and no way to combine them. The worst variable decides whether it is safe, and that is the conservative choice.

---

## 8. Segment miles and route stats

Each checkpoint stands for the stretch of road **from halfway back to the previous checkpoint to halfway forward to the next one**:

```
d = [mile of each checkpoint], with d[0] = 0 and d[-1] = route distance
seg[i] = (d[min(i+1, n-1)] - d[max(i-1, 0)]) / 2
```
- The first checkpoint gets half of the first gap. The last checkpoint gets half of the last gap.
- `sum(seg) == route distance`, always.
- Why the midpoint rule: the weather at a checkpoint is the best estimate for the road on both sides of it. A "following segment only" rule would give the destination zero miles and push every risk forward by one gap.
- Segment miles are computed from the unrounded checkpoint miles. Each checkpoint's `segment_miles` is shown with 1 decimal, like every other distance in the API.

**Checkpoint placement** (`checkpoints.py`): checkpoints sit at mile 0, N, 2N, ... and at the destination. If the last regular checkpoint is less than 0.1 mile before the destination, it is dropped, so the route does not end with a tiny segment.

**Route stats** (every mile value rounded half up to 1 decimal):
- `no_travel_miles` = the sum of `seg[i]` where the level is 4
- `severe_miles` = the sum where the level is exactly 3 (No Travel is counted separately)
- `high_miles` = the sum where the level is 2
- `moderate_miles` and `low_miles` the same way
- `unknown_miles` = the sum where the level is `null`
- `avg_risk` = `sum(level_i * seg_i) / sum(seg_i)` over **known** checkpoints only, rounded half up to **1 decimal**. No Travel counts as 4. If every checkpoint is unknown, `avg_risk = null`.
- `max_risk` = the highest known level

**Why the average has 1 decimal:** on an 800-mile trip with 25-mile checkpoints, one checkpoint moving up one level changes the average by about 0.03. So a difference in the second decimal only shows where the checkpoints happened to land. In a real Dallas-Denver plan, comparing at 2 decimals let a detour that was 2 hours slower win over a route with the same Severe and High miles. With 1 decimal, the brief's last step (shortest travel time) decides when the risk is really the same.

**The interval changes the result a little.** At 50-mile spacing, a short storm can fall between checkpoints. This is expected sampling behaviour. 10 miles is the most accurate setting.

---

## 9. Ranking and recommendation

Brief order: (1) fewest Severe miles, (2) fewest High miles, (3) lowest average risk, (4) shortest travel time.

**No Travel:** the brief does not mention No Travel in the ranking. But No Travel is worse than Severe and means "do not drive this". So:
- **Any route with No Travel miles is ranked after every route without them.** Between No Travel routes, fewer No Travel miles wins first.
- Why: if we only counted level-3 miles, a route with 50 No Travel miles and 0 Severe miles would beat a route with 5 Severe miles. That is clearly against the brief's safety intent.

**Missing data:** there is no extra ranking key for it, so the brief's order is kept exactly. Instead, missing data is shown, not hidden: the card shows "No data" miles, the status becomes "caution", and the reason says how many miles have no forecast. Why: Open-Meteo rarely has gaps inside its forecast range, and changing the brief's order for a rare case would be one more rule to defend.

**Exact sort key (ascending, the first route wins):**
```python
def rank_key(route):
    stats = route["stats"]
    avg = stats["avg_risk"] if stats["avg_risk"] is not None else 9
    return (
        stats["no_travel_miles"] > 0,                 # A. No Travel routes go last
        round_half_up(stats["no_travel_miles"], 1),   # B. fewer No Travel miles
        round_half_up(stats["severe_miles"], 1),      # brief 1
        round_half_up(stats["high_miles"], 1),        # brief 2
        round_half_up(avg, 1),                        # brief 3
        route["duration_s"],                          # brief 4
        route["id"],                                  # stable final tie-break
    )
```
- Miles are compared at 0.1 mile and the average at 1 decimal: the same numbers the user sees on the cards. Why: without rounding, float noise would almost always decide at step 3, so step 4 (travel time) could never happen.
- `avg_risk = null` (every checkpoint unknown) is treated as 9, which is worse than any real average (the maximum is 4), so such a route loses at step 3.

**Recommendation:**
- The recommended route is the first one after sorting. Every route gets `rank` 1..n.
- Status:
  - `"no_safe_route"`: the recommended route has No Travel miles. Because of key A, this means every route has them. The UI shows a red banner: "No safe route: every route has No Travel miles. Consider another departure time." We still show the least bad route, but we do not call it safe.
  - `"caution"`: the recommended route has High, Severe or unknown miles (any of them > 0). Banner: "Drive with caution: the recommended route has risky weather or missing data."
  - `"ok"`: everything else. Banner: "Good to go: no High, Severe or No Travel weather on the recommended route."

**Reason text:** we compare the recommended route with the rank-2 route and find the first key position where they differ. Miles use `{a:.1f}`, averages use 1 decimal (or "no data" when the average is `null`), durations use `format_duration`.

| First difference | Text |
|---|---|
| A | "Only route(s) without No Travel segments." |
| B | "Fewest No Travel miles ({a:.1f} vs {b:.1f})." |
| Severe | "Fewest Severe miles ({a:.1f} vs {b:.1f})." |
| High | "Same Severe miles; fewest High miles ({a:.1f} vs {b:.1f})." |
| Average | "Same Severe and High miles; lowest average risk ({a} vs {b})." |
| Duration | "Same Severe and High miles and the same average risk ({avg}); fastest ({a} vs {b})." with times like "13 h 10 min" |
| Duration, but both times print the same (less than a minute apart) | "Same Severe and High miles and the same average risk ({avg}); about the same travel time ({a}); picked Route A." |
| Only 1 route | "Only route available." |
| No difference (only the id) | "Routes are equal on every criterion; picked Route A." (the label of the winner) |

Why the duration text lists what is equal instead of saying "same risk": Moderate miles are not a ranking key, and the 1-decimal average can be equal while Moderate miles differ (for example 10 Moderate miles vs 0 on a 400-mile trip are both 0.0). The text only claims what is really the same, and the route cards show the Moderate miles.

**Unknown miles note:** if the recommended route has `unknown_miles > 0`, a space and `"{u:.1f} mi without forecast data."` are added to the end of the reason.

**Travel time = driving time.** The ranking uses TomTom's driving time (`duration_s`). The arrival time also includes rest breaks (`rest_s`, section 14). With our rest rules a longer drive always gives a later arrival, so ranking by either one gives the same order.

**format_duration (exact rule):**
```python
def format_duration(seconds: int) -> str:
    minutes = (int(seconds) + 30) // 60      # nearest minute, half up
    h, m = divmod(minutes, 60)
    return f"{h} h {m} min"
```

---

## 10. Heatmap cell risk

**Cells** (`heatmap.build_corridor_cells`):
- Each route is sampled every 25 km. At every sample we take 5 points: on the route and 25 km and 50 km to the left and right of it. So the corridor is about 100 km wide.
- Each point is snapped to a 0.5-degree cell. Duplicates are removed, and the cells are sorted by (lat, lon), so the cell index is stable and can be the map feature id.
- If that gives more than **220** cells, we use 1.0-degree cells, and if 1.0 degree still gives more than 220, 2.0-degree cells with the warning "Heatmap is coarse (2-degree cells) on this long trip."
- Why 220 (the first plan said 150): a Dallas-Denver plan with 3 routes needs about 160-170 cells at 0.5 degree. With 150 it fell back to coarse 1.0-degree cells. 220 keeps the main demo trips sharp (a test checks that the 3 Dallas-Denver fixture routes keep 0.5-degree cells).
- Cell centers are multiples of 0.5 (or 1.0, 2.0), so they are also points of the 0.25-degree weather grid. Only the cell centers that the checkpoints did not already fetch are requested.
- **Short weather budget:** if those new points do not fit in our weather budget for this minute (`RateLimited`), we try again with the next bigger cell size, which needs fewer new points, and add the warning "Heatmap uses bigger cells, because the weather limit was close." The budget check runs before any HTTP call, so a refused try costs nothing. Why: on a real Seattle-Miami plan the checkpoints used 182 points and the heatmap cells needed 263 more, which is over 400, so the heatmap was skipped on every first plan. Only if even 2.0-degree cells do not fit is the heatmap skipped (with a warning). With the browser's weather (`weather_source: "browser"`) there is no budget: the browser was asked for every 0.5-degree (or 1.0 / 2.0 on very long trips) cell center, so the heatmap keeps its normal cells.

**Risk per cell and hour** (`heatmap.build_grid`):
- The same `classify(wind, rain, snow, load_lb)` with the user's load.
- Hour 0 = **now**, floored to the hour (`start_iso`, `window_start = "now"`). Hour h = `start_iso + h` hours, for h = 0..48 (49 hours). These are exact hour marks, so the hour pick uses that hour only (wind at h, and rain + showers and snow labelled h).
- Why now and not the departure: the brief asks for a "0-48 hour forecast slider", which reads as forecast lead time from now, like a normal weather app. The departure hour is marked on the slider (`departure_offset_h` = whole hours from `start_iso` to the departure, rounded down), and the slider starts there.
- **Exception:** when the departure is more than 48 hours after now (departures up to 7 days ahead are allowed), a window from now would show nothing of the trip. Then hour 0 is the departure hour, floored (`window_start = "departure"`, `departure_offset_h = 0`), the slider labels say "departure +5 h", and the slider card explains it. The forecast covers 10 days, so the whole window has data.
- Missing data gives `-1`.
- When the load changes, a new plan request is needed, because the load is a form input.
- If the heatmap weather cannot be fetched (budget or service error), the plan is still returned, with `heatmap: null` and a warning. One exception starts the browser fallback: in `auto` mode, when Open-Meteo itself blocked the server (429, so `om:blocked` is set) and the plan has no heatmap, the server answers 409 `WEATHER_NEEDED`, and the browser downloads the weather for the checkpoints and every cell. Our own budget or a 5xx during the heatmap does not start it.

---

## 11. Test cases: checkpoint classification

Covered by `backend/planner/tests/test_risk.py` (`test_section_11_level`, plus the limiting, load-rule and rounding tests). The inputs are already rounded values unless the row says "raw". Load is in lb.

| # | wind | rain | snow | load | Expected | Why |
|---|---|---|---|---|---|---|
| 1 | 0.0 | 0.00 | 0.00 | 20000 | 0 Low | Calm |
| 2 | 24.9 | 0.00 | 0.00 | 20000 | 0 Low | Just under 25 |
| 3 | 25.0 | 0.00 | 0.00 | 20000 | 1 Moderate | 25 included in Moderate |
| 4 | 34.9 | 0.00 | 0.00 | 20000 | 1 Moderate | [25,35) covers decimals |
| 5 | 35.0 | 0.00 | 0.00 | 20000 | 2 High | 35 starts High |
| 6 | 35.0 | 0.00 | 0.00 | 40000 | 2 High | Exactly 40,000 is not "over 40,000" |
| 7 | 35.0 | 0.00 | 0.00 | 40001 | 3 Severe | Rule L3 |
| 8 | 44.9 | 0.00 | 0.00 | 45000 | 3 Severe | Rule L3, top of range |
| 9 | 38.0 | 0.00 | 0.00 | 35000 | 2 High | 35k is between the rules, no change |
| 10 | 45.0 | 0.00 | 0.00 | 30000 | 3 Severe | Exactly 30,000 is not "over 30,000" |
| 11 | 45.0 | 0.00 | 0.00 | 30001 | 4 No Travel | Rule L2 |
| 12 | 54.9 | 0.00 | 0.00 | 10000 | 3 Severe | Light load, no rule |
| 13 | 55.0 | 0.00 | 0.00 | 1 | 4 No Travel | Rule L1, any load |
| 14 | 10.0 | 0.09 | 0.00 | 20000 | 0 Low | Rain under 0.10 |
| 15 | 10.0 | 0.10 | 0.00 | 20000 | 1 Moderate | 0.10 included in Moderate |
| 16 | 10.0 | 0.25 | 0.00 | 20000 | 2 High | Shared boundary goes up |
| 17 | 10.0 | 0.50 | 0.00 | 20000 | 3 Severe | Shared boundary goes up |
| 18 | 10.0 | 1.00 | 0.00 | 20000 | 3 Severe | Brief says ">1.00" for No Travel |
| 19 | 10.0 | 1.01 | 0.00 | 20000 | 4 No Travel | Over 1.00 |
| 20 | 10.0 | 0.00 | 0.49 | 20000 | 0 Low | Snow under 0.5 |
| 21 | 10.0 | 0.00 | 0.50 | 20000 | 1 Moderate | 0.5 included |
| 22 | 10.0 | 0.00 | 1.00 | 20000 | 2 High | Shared boundary goes up |
| 23 | 10.0 | 0.00 | 2.00 | 20000 | 3 Severe | Shared boundary goes up |
| 24 | 10.0 | 0.00 | 3.00 | 20000 | 3 Severe | Brief says ">3.0" for No Travel |
| 25 | 10.0 | 0.00 | 3.01 | 20000 | 4 No Travel | Over 3.0 |
| 26 | 30.0 | 0.32 | 0.00 | 20000 | 2 High, limiting ["rain"] | Max of Moderate wind and High rain |
| 27 | 40.0 | 0.00 | 3.50 | 45000 | 4 No Travel, limiting ["snow"] | Wind is Severe by L3, snow is No Travel, max wins |
| 28 | 40.0 | 0.00 | 0.00 | 45000 | 3 Severe, load_rule set | The popup shows the L3 text |
| 29 | 20.0 | 0.30 | 1.50 | 20000 | 2 High, limiting ["snow","rain"] | Tie: both listed, in the order wind, snow, rain |
| 30 | 10.0 | None | 0.00 | 20000 | null, no_data true | Unknown is not Low |
| 31 | raw 34.96 | 0.00 | 0.00 | 20000 | 2 High (shown as 35.0) | Round to 1 decimal, then classify |
| 32 | 10.0 | rain 0.08 + showers 0.03 | 0.00 | 20000 | 1 Moderate (0.11) | Rain = rain + showers |
| 33 | raw 24.95 | 0.00 | 0.00 | 20000 | 1 Moderate (shown as 25.0) | Half-up rounding, not Python `round()` (which gives 24.9) |
| 34 | 10.0 | raw 0.245 | 0.00 | 20000 | 2 High (shown as 0.25) | Half-up rounding to 2 decimals |

---

## 12. Test cases: segment miles and route stats

Covered by `backend/planner/tests/test_risk.py` (`test_s1_...` to `test_s5_...`).

**S1.** Route 25.0 mi, N = 10.
- Checkpoints at 0, 10, 20, 25.
- seg = [5.0, 10.0, 7.5, 2.5]. Sum = 25.0.
- With levels [0, 2, 3, 0]:
  - high_miles = 10.0, severe_miles = 7.5, low_miles = 7.5
  - avg_risk = (0*5 + 2*10 + 3*7.5 + 0*2.5) / 25 = 1.70, shown as **1.7**

**S2.** Route 8.0 mi, N = 10. Checkpoints at 0 and 8. seg = [4.0, 4.0].

**S3.** Route 30.0 mi, N = 10. Checkpoints at 0, 10, 20, 30, with no duplicate at 30. seg = [5, 10, 10, 5].

**S4.** Route 30.05 mi, N = 10.
- The last regular target (30) is within 0.1 mi of the end, so it is dropped.
- Checkpoints at 0, 10, 20, 30.05. seg = [5, 10, 10.025, 5.025].
- (The drop itself is tested in `test_checkpoints.py`, `test_drop_rule_route_30_05_miles`.)

**S5.** Route 20 mi, N = 10, levels [0, 4, null].
- seg = [5, 10, 5]
- no_travel_miles = 10, unknown_miles = 5, severe_miles = 0 (No Travel is not counted as Severe)
- avg_risk = (0*5 + 4*10) / 15 = 2.666..., shown as **2.7**

---

## 13. Test cases: ranking

Covered by `backend/planner/tests/test_ranking.py` (`test_r1_...` to `test_r5_...`, plus one test per reason text).

**Unless a table lists a value:** distance_mi = 800, unknown_miles = 0, no_travel = 0, severe = 0, high = 0, duration_s = 46800, id = A:0, B:1, C:2.

**R1: average risk breaks the tie**

| Route | no_travel | severe | high | avg | duration_s |
|---|---|---|---|---|---|
| A | 0 | 0.0 | 30.0 | 0.80 | 50400 |
| B | 0 | 10.0 | 0.0 | 0.50 | 46800 |
| C | 0 | 0.0 | 30.0 | 0.70 | 54000 |

Expected order: **C, A, B**. B is last, even though it is the fastest and has the lowest average, because Severe miles come first.
Reason: "Same Severe and High miles; lowest average risk (0.7 vs 0.8)." Status: caution.

**R2: No Travel goes last, and time breaks the tie**

| Route | no_travel | severe | high | avg | duration_s |
|---|---|---|---|---|---|
| A | 5.0 | 0.0 | 0.0 | 0.40 | 46800 |
| B | 0 | 40.0 | 0.0 | 1.50 | 54000 |
| C | 0 | 40.0 | 0.0 | 1.50 | 50400 |

Expected order: **C, B, A**.
Reason: "Same Severe and High miles and the same average risk (1.5); fastest (14 h 0 min vs 15 h 0 min)." Status: caution.

**R3: every route has No Travel**

| Route | no_travel | severe | high | avg | duration_s |
|---|---|---|---|---|---|
| A | 12.5 | 0 | 0 | 1.0 | 40000 |
| B | 5.0 | 10.0 | 0 | 1.2 | 41000 |
| C | 5.0 | 0.0 | 0 | 1.1 | 42000 |

Expected order: **C, B, A**.
Reason: "Fewest Severe miles (0.0 vs 10.0)." Status: **no_safe_route**.

**R4: rounding of the average lets time decide**

| Route | no_travel | severe | high | avg (raw) | duration_s |
|---|---|---|---|---|---|
| A | 0 | 0 | 0 | 0.704 | 40000 |
| B | 0 | 0 | 0 | 0.701 | 42000 |

Both averages round to 0.7, so it is a tie, and the shorter time wins. Expected order: **A, B**.
Reason: "Same Severe and High miles and the same average risk (0.7); fastest (11 h 7 min vs 11 h 40 min)." Status: **ok**.

**R5: missing data does not change the order, but sets caution**

| Route | no_travel | severe | high | avg | unknown_miles | duration_s |
|---|---|---|---|---|---|---|
| A | 0 | 0 | 0 | 0.10 | 240.0 | 46800 |
| B | 0 | 0 | 0 | 0.90 | 0 | 46800 |

Expected order: **A, B** (the brief's order: same Severe and High miles, so the lower average wins).
Reason: "Same Severe and High miles; lowest average risk (0.1 vs 0.9). 240.0 mi without forecast data." Status: **caution**.

**R6: a small average difference does not beat a much faster route** (`test_small_average_difference_lets_travel_time_decide`, numbers from a real Dallas-Denver plan)

| Route | no_travel | severe | high | avg (raw) | duration_s |
|---|---|---|---|---|---|
| A (detour) | 0 | 0 | 0 | 0.06 | 49740 |
| B | 0 | 0 | 0 | 0.09 | 42600 |

Both averages are 0.1 at 1 decimal, so time decides. Expected order: **B, A**.
Reason: "Same Severe and High miles and the same average risk (0.1); fastest (11 h 50 min vs 13 h 49 min)."

**R7: Moderate miles differ, but the 1-decimal averages are equal** (`test_time_reason_does_not_say_same_risk_when_moderate_miles_differ`, numbers from a real Cheyenne-Salt Lake City plan): A has 10.0 Moderate miles and 6 h 29 min, B has 0 Moderate miles and 9 h 11 min; both averages are 0.0. A wins on time. Reason: "Same Severe and High miles and the same average risk (0.0); fastest (6 h 29 min vs 9 h 11 min)."

**Other reason texts tested:** "Only route available.", "Routes are equal on every criterion; picked Route A.", "Only route(s) without No Travel segments.", "Fewest No Travel miles (5.0 vs 12.5).", "Same Severe miles; fewest High miles (12.5 vs 40.0).", and "Same Severe and High miles; lowest average risk (3.5 vs no data)." (a route whose checkpoints are all unknown loses at step 3).

**F1-F3 (`format_duration`, in `test_risk.py`):** 40000 gives "11 h 7 min" (11 h 6 min 40 s rounds up), 50400 gives "14 h 0 min", 90 gives "0 h 2 min" (1.5 min rounds half up).

---

## 14. Test cases: checkpoint placement and hour pick

**P1 (equator line, haversine path)** — `test_checkpoints.py`, `test_p1_haversine_path`:
- Polyline from (0, 0) to (0, 1) [lat, lon], with 11 evenly spaced points.
- Progress anchors: (index 0, 0 s) and (index 10, 3600 s), with no `distanceInMeters`.
- Route length = the haversine total, about 111,195 m, or **69.09 mi**.
- With N = 10:
  - Checkpoints at miles 0, 10, 20, 30, 40, 50, 60, 69.09 (8 checkpoints).
  - The checkpoint at mile 10 has lon about **0.14473**, and its ETA is departure + about **521 s** (3600 * 10 / 69.09).
  - The last ETA is departure + 3600 s.

**P1b (equator line, TomTom distance path)** — `test_p1b_tomtom_distance_path`: the same line, but progress has one entry for every point i (0..10) with `distanceInMeters` = the cumulative distance and `travelTimeInSeconds` = 360 * i. Same checkpoints, lon and ETAs as P1.

How the code measures distance and time along a real route:
- Distance: TomTom's own `distanceInMeters` is used only when progress has an entry for every point. Real TomTom answers are sparse (about 93-198 progress entries for 10,000-11,000 points), so in practice we measure the polyline with haversine and scale it so the total equals TomTom's `lengthInMeters`.
- Time: the progress entries are (distance, seconds) anchors, plus (0, 0) at the start and (length, travel time) at the end. The driving time to a checkpoint is a straight line between the two anchors around it.

**Rest breaks** (`checkpoints.rest_seconds`, tested in `test_checkpoints.py`): TomTom's travel time is non-stop driving. One truck driver must stop (US hours-of-service rules, simplified):
- a 30-minute break after 8 hours of driving,
- 10 hours off duty after 11 hours of driving (this also resets the 8-hour count).

```
finished_shifts = ceil(driving / 11 h) - 1          # full 11-hour shifts before this point
rest = finished_shifts * (30 min + 10 h)
if driving - finished_shifts * 11 h > 8 h: rest += 30 min
ETA = departure + driving + rest
```
- A break is only counted when more driving follows it: exactly 8 h of driving has no break yet, and exactly 11 h has only the 30-minute break.
- Examples: 11 h 50 min of driving (Dallas-Denver) gets 10 h 30 min of rest; 47 h 12 min (Seattle-Miami) gets 4 x 10 h 30 min = 42 h.
- Left out on purpose: the 14-hour window (with these breaks the 11-hour limit is always reached first, after 11.5 h on duty), the weekly 60/70-hour limits, fuel stops and team drivers. We assume the driver starts the trip rested.
- Each route has `rest_s` (the total rest) and `arrival_iso` includes it; `duration_s` stays the driving time.

**P2** — `test_p2_interval_50`: the P1 line with N = 50 gives checkpoints at 0, 50 and 69.09.

**H1** — `test_weather.py`, `test_h1_twenty_minutes_after_the_hour`: a series at T0, T0+1h, T0+2h with wind [10, 20, 30], rain [0, 0.2, 0.4], showers [0, 0.05, 0].
- ETA = T0 + 20 min gives wind 13.3, and rain 0.25 (taken from T0+1h), which is High.

**H2** — `test_h2_eta_exactly_on_the_hour`: ETA = T0 + 1h exactly gives wind 20.0 and rain 0.25 (from T0+1h).

**H3** — `test_h3_eta_after_the_series_is_no_data`: ETA = T0 + 3h, which is past the series, gives no data.
