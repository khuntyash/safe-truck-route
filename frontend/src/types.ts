// Types that mirror the backend JSON exactly (backend/planner/services/plan.py).
// All times are ISO 8601 strings in UTC ("2026-12-01T14:00:00Z").
// Distances are miles, durations are seconds.

/** 0 Low, 1 Moderate, 2 High, 3 Severe, 4 No Travel. */
export type RiskLevel = 0 | 1 | 2 | 3 | 4

/** Inside heatmap arrays, -1 means "no data". */
export type HeatmapRisk = RiskLevel | -1

export type RiskLabel = 'Low' | 'Moderate' | 'High' | 'Severe' | 'No Travel' | 'No data'

export type LimitingFactor = 'wind' | 'snow' | 'rain'

export type RecommendationStatus = 'ok' | 'caution' | 'no_safe_route'

/** A place picked from the geocode list. */
export interface Place {
  label: string
  lat: number
  lon: number
}

/** POST /api/plan/ body. */
export interface PlanRequest {
  origin: Place
  destination: Place
  departure_iso: string
  load_lb: number
  interval_miles: 10 | 25 | 50
  /**
   * Only on the second request of the browser weather fallback: the forecast
   * that the browser downloaded from Open-Meteo (see src/browserWeather.ts).
   */
  weather?: BrowserWeather
}

/** One point as [lat, lon]. */
export type LatLon = [number, number]

/**
 * What the server asks the browser to download (inside a 409 WEATHER_NEEDED error).
 * The server sends it when its own shared Open-Meteo quota is used up.
 */
export interface WeatherRequest {
  /** The points to download, in this order. */
  points: LatLon[]
  /** The first hour needed, unix seconds (a multiple of 3600). */
  start_unix: number
  /** How many hourly values are needed from start_unix (1..264). */
  hours: number
  open_meteo: {
    /** "https://api.open-meteo.com/v1/forecast" */
    url: string
    /** Query parameters to send as they are (hourly fields, units, days...). */
    params: Record<string, string | number>
    /** Points per GET request. */
    chunk_size: number
  }
}

/** An hourly value per point: values[pointIndex][hourIndex] (null = no data). */
export type PointHours = (number | null)[][]

/**
 * The forecast the browser sends back in PlanRequest.weather.
 * Every array has one inner list per point, with `hours` values each.
 * Wind and gust are mph; rain, showers and snow are inches per hour.
 */
export interface BrowserWeather {
  start_unix: number
  hours: number
  /** The same list as WeatherRequest.points. */
  points: LatLon[]
  wind: PointHours
  gust: PointHours
  rain: PointHours
  showers: PointHours
  snow: PointHours
}

/** Who downloaded the forecast for a plan. */
export type WeatherSource = 'server' | 'browser' | 'synthetic'

/** The request as the server understood it (inside the plan response). */
export interface PlanRequestEcho {
  origin: Place
  destination: Place
  departure_iso: string
  depart_now: boolean
  load_lb: number
  interval_miles: number
  vehicle_weight_kg: number
  assumed_tare_kg: number
}

export interface Recommendation {
  route_id: number
  status: RecommendationStatus
  reason: string
}

export interface RouteStats {
  no_travel_miles: number
  severe_miles: number
  high_miles: number
  moderate_miles: number
  low_miles: number
  unknown_miles: number
  /** null when every checkpoint has no data. */
  avg_risk: number | null
  max_risk: RiskLevel | null
}

export interface Checkpoint {
  idx: number
  mile: number
  segment_miles: number
  lat: number
  lon: number
  eta_iso: string
  wind_mph: number | null
  gust_mph: number | null
  rain_in_hr: number | null
  snow_in_hr: number | null
  wind_level: RiskLevel | null
  rain_level: RiskLevel | null
  snow_level: RiskLevel | null
  /** null = no forecast data for this checkpoint. */
  risk: RiskLevel | null
  risk_label: RiskLabel
  limiting: LimitingFactor[]
  load_rule: string | null
  no_data: boolean
}

export interface LineStringGeometry {
  type: 'LineString'
  /** [lon, lat] pairs. */
  coordinates: [number, number][]
}

export interface Route {
  id: number
  label: string
  source: 'tomtom' | 'via_waypoint'
  via: { lat: number; lon: number } | null
  rank: number
  recommended: boolean
  distance_mi: number
  /** Driving time from TomTom. The ranking uses this. */
  duration_s: number
  departure_iso: string
  /**
   * Rest breaks on the way, in seconds (one driver: 30 min after 8 h of
   * driving, 10 h off after 11 h). arrival_iso and every checkpoint ETA include them.
   */
  rest_s: number
  arrival_iso: string
  geometry: LineStringGeometry
  stats: RouteStats
  checkpoints: Checkpoint[]
}

export interface Heatmap {
  cell_deg: number
  /** Hour 0 of the slider, floored to the hour: now, or the departure (see window_start). */
  start_iso: string
  /** "now" normally; "departure" when the departure is more than 48 h away. */
  window_start: 'now' | 'departure'
  hours: number
  /** Whole hours from start_iso to the departure, or null if more than 48. */
  departure_offset_h: number | null
  /** Cell centers as [lon, lat]. The index is the map feature id. */
  cells: [number, number][]
  /** risk[hour][cellIndex] */
  risk: HeatmapRisk[][]
  /** wind[hour][cellIndex] in mph (null = no data). */
  wind: (number | null)[][]
  /** rain[hour][cellIndex] in in/hr. */
  rain: (number | null)[][]
  /** snow[hour][cellIndex] in in/hr. */
  snow: (number | null)[][]
}

/** POST /api/plan/ 200 response. */
export interface PlanResponse {
  request: PlanRequestEcho
  generated_at: string
  synthetic_weather: boolean
  /** "browser" when the browser weather fallback was used (the server's quota was used up). */
  weather_source: WeatherSource
  recommendation: Recommendation
  warnings: string[]
  routes: Route[]
  /** null (with a warning) when the heatmap weather could not be fetched. */
  heatmap: Heatmap | null
}

/** GET /api/geocode/?q=... response item (the same shape as a picked Place). */
export type GeocodeResult = Place

/** GET /api/geocode/?q=... response. An empty list means "no place found". */
export interface GeocodeResponse {
  results: GeocodeResult[]
}

/** GET /api/health/ response. */
export interface HealthResponse {
  ok: boolean
}

/**
 * Error codes the UI knows. All but the last two come from the server
 * (backend/planner/errors.py). NETWORK and TIMEOUT are made by the frontend
 * when there is no answer from the server (or from the weather service).
 * WEATHER_NEEDED is not shown to the user: postPlan() answers it by
 * downloading the forecast in the browser.
 */
export type ApiErrorCode =
  | 'VALIDATION_ERROR'
  | 'NO_ROUTE'
  | 'RATE_LIMITED'
  | 'UPSTREAM_ERROR'
  | 'INTERNAL'
  | 'NOT_FOUND'
  | 'BAD_REQUEST'
  | 'WEATHER_NEEDED'
  | 'NETWORK'
  | 'TIMEOUT'

/** The "error" object inside every non-200 API response, as the server sends it. */
export interface ApiErrorJson {
  code: string
  message: string
  /** Seconds to wait (only for RATE_LIMITED). */
  retry_after_s?: number
  /** The request field that is wrong, e.g. "load_lb" or "origin.lat" (only for some VALIDATION_ERRORs). */
  field?: string
  /** What the browser must download (only for WEATHER_NEEDED, HTTP 409). */
  weather_request?: WeatherRequest
}

/** Every non-200 API response has this shape (backend/planner/errors.py). */
export interface ApiErrorBody {
  error: ApiErrorJson
}
