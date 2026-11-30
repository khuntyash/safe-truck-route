// All calls to our Django API. The URLs are relative (/api/...), so the same
// code works in development (Vite forwards /api to Django) and in production
// (Django serves the page and the API from the same address). No keys here.
//
// Every failure becomes an ApiError with a code the UI understands:
// - the server's own error JSON: {"error": {"code", "message", "retry_after_s"?, "field"?}}
// - NETWORK: no answer at all (offline, server down)
// - TIMEOUT: the server did not answer in time
//
// One code is handled here and never shown: WEATHER_NEEDED (HTTP 409). The
// server says its shared weather quota is used up, so postPlan() downloads the
// forecast in the browser (src/browserWeather.ts) and sends the plan again.
import { fetchBrowserWeather } from './browserWeather'
import type {
  ApiErrorBody,
  ApiErrorCode,
  GeocodeResponse,
  GeocodeResult,
  HealthResponse,
  PlanRequest,
  PlanResponse,
  WeatherRequest,
} from './types'

const PLAN_TIMEOUT_MS = 90_000 // a plan on a cold free server can take a long time
const GEOCODE_TIMEOUT_MS = 10_000
const HEALTH_TIMEOUT_MS = 90_000 // a sleeping free server can take about a minute to wake up

const SERVER_CODES: ApiErrorCode[] = [
  'VALIDATION_ERROR',
  'NO_ROUTE',
  'RATE_LIMITED',
  'UPSTREAM_ERROR',
  'INTERNAL',
  'NOT_FOUND',
  'BAD_REQUEST',
  'WEATHER_NEEDED',
]

// Each error gets its own number. React uses it as a key, so for example the
// "Try again in N s" countdown starts again for every new error.
let nextErrorId = 1

interface ApiErrorOptions {
  status?: number
  retryAfterS?: number
  field?: string
  weatherRequest?: WeatherRequest | null
  fromBrowser?: boolean
}

export class ApiError extends Error {
  readonly code: ApiErrorCode
  /** HTTP status, or null when the server did not answer. */
  readonly status: number | null
  /** Seconds to wait before trying again (RATE_LIMITED only). */
  readonly retryAfterS: number | null
  /** The request field that is wrong, e.g. "load_lb" (some VALIDATION_ERRORs only). */
  readonly field: string | null
  /** What the browser must download (WEATHER_NEEDED only). */
  readonly weatherRequest: WeatherRequest | null
  /**
   * True when the error happened in the browser's own weather download
   * (open-meteo.com), not on our server. The banner then shows the message as it is.
   */
  readonly fromBrowser: boolean
  readonly id: number

  constructor(code: ApiErrorCode, message: string, options: ApiErrorOptions = {}) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = options.status ?? null
    this.retryAfterS = options.retryAfterS ?? null
    this.field = options.field ?? null
    this.weatherRequest = options.weatherRequest ?? null
    this.fromBrowser = options.fromBrowser ?? false
    this.id = nextErrorId++
  }
}

/** Turn anything that was thrown into an ApiError (unknown errors become INTERNAL). */
export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error
  return new ApiError('INTERNAL', 'Something went wrong.')
}

/** True when the value has the {"error": {"code", "message"}} shape. */
function isErrorBody(body: unknown): body is ApiErrorBody {
  if (typeof body !== 'object' || body === null || !('error' in body)) return false
  const error = (body as ApiErrorBody).error
  return typeof error === 'object' && error !== null && typeof error.code === 'string' && typeof error.message === 'string'
}

/** True when the value looks like a WeatherRequest (we check the parts the browser uses). */
function isWeatherRequest(value: unknown): value is WeatherRequest {
  if (typeof value !== 'object' || value === null) return false
  const request = value as WeatherRequest
  const openMeteo = request.open_meteo
  return (
    Array.isArray(request.points) &&
    request.points.every((point) => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite)) &&
    Number.isInteger(request.start_unix) &&
    Number.isInteger(request.hours) &&
    typeof openMeteo === 'object' &&
    openMeteo !== null &&
    typeof openMeteo.url === 'string' &&
    typeof openMeteo.params === 'object' &&
    openMeteo.params !== null &&
    Number.isInteger(openMeteo.chunk_size)
  )
}

/** Build the ApiError for a non-200 answer. */
function errorFromResponse(status: number, body: unknown): ApiError {
  if (isErrorBody(body)) {
    const { code, message, retry_after_s, field, weather_request } = body.error
    const knownCode = SERVER_CODES.find((known) => known === code) ?? 'INTERNAL'
    const weatherRequest = isWeatherRequest(weather_request) ? weather_request : null
    return new ApiError(knownCode, message, { status, retryAfterS: retry_after_s, field, weatherRequest })
  }
  // No error JSON: the answer came from something in front of Django
  // (the dev proxy when Django is not running, or the host's gateway).
  if (status === 502 || status === 503 || status === 504) {
    return new ApiError('NETWORK', 'Cannot reach the server.', { status })
  }
  return new ApiError('INTERNAL', 'Something went wrong.', { status })
}

/** Read the body as JSON. Returns null when it is empty or not JSON (for example an HTML error page). */
async function readJson(response: Response): Promise<unknown> {
  const text = await response.text()
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

/**
 * fetch() with a timeout and our error handling.
 * `signal` lets the caller cancel the request (the geocode box does this when
 * the user keeps typing). A cancelled request throws the browser's AbortError,
 * which callers ignore. It is not shown to the user.
 */
async function request<T>(path: string, init: RequestInit, timeoutMs: number, signal?: AbortSignal): Promise<T> {
  const controller = new AbortController()
  let timedOut = false
  const timer = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, timeoutMs)
  const cancel = () => controller.abort()
  if (signal?.aborted) controller.abort()
  signal?.addEventListener('abort', cancel)

  try {
    const response = await fetch(path, {
      ...init,
      headers: { Accept: 'application/json', ...init.headers },
      signal: controller.signal,
    })
    const body = await readJson(response)
    if (!response.ok) {
      throw errorFromResponse(response.status, body)
    }
    if (body === null) {
      throw new ApiError('INTERNAL', 'The server sent an answer we could not read.', { status: response.status })
    }
    return body as T
  } catch (error) {
    if (error instanceof ApiError) throw error
    if (signal?.aborted) throw error // cancelled by the caller: pass the AbortError on
    if (timedOut) throw new ApiError('TIMEOUT', 'The server took too long to answer.')
    throw new ApiError('NETWORK', 'Cannot reach the server.')
  } finally {
    window.clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
}

/** Wake-up ping. Called as soon as the page loads. */
export function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return request<HealthResponse>('/api/health/', { method: 'GET' }, HEALTH_TIMEOUT_MS, signal)
}

/** Place search for the trip form. An empty list means "no place found". */
export async function getGeocode(query: string, signal?: AbortSignal): Promise<GeocodeResult[]> {
  const path = `/api/geocode/?q=${encodeURIComponent(query)}`
  const data = await request<GeocodeResponse>(path, { method: 'GET' }, GEOCODE_TIMEOUT_MS, signal)
  return data.results
}

/**
 * What postPlan() is doing now, so the page can show the steps:
 * - routing:         first request: the server finds the routes (and checks the weather if it can)
 * - browser_weather: the browser downloads the forecast the server asked for
 * - scoring:         second request: the server scores the risk and ranks the routes
 */
export type PlanStage = 'routing' | 'browser_weather' | 'scoring'

/** One POST /api/plan/ request. */
function sendPlan(body: PlanRequest, signal?: AbortSignal): Promise<PlanResponse> {
  const init: RequestInit = {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
  return request<PlanResponse>('/api/plan/', init, PLAN_TIMEOUT_MS, signal)
}

/**
 * The full trip plan: routes, checkpoints, recommendation and heatmap.
 *
 * If the server answers WEATHER_NEEDED (its shared weather quota is used up),
 * the browser downloads the forecast the server asked for and sends the same
 * plan again with it. This happens at most once per call.
 * `onProgress` tells the page which stage is running, so it can say so.
 * `signal` cancels everything (a cancelled call throws the browser's AbortError).
 */
export async function postPlan(
  body: PlanRequest,
  onProgress?: (stage: PlanStage) => void,
  signal?: AbortSignal,
): Promise<PlanResponse> {
  onProgress?.('routing')
  try {
    return await sendPlan(body, signal)
  } catch (error) {
    if (!(error instanceof ApiError) || error.code !== 'WEATHER_NEEDED') throw error
    if (!error.weatherRequest) {
      throw new ApiError('INTERNAL', 'The server asked for weather data but did not say which.')
    }

    onProgress?.('browser_weather')
    const weather = await fetchBrowserWeather(error.weatherRequest, signal ?? new AbortController().signal)
    onProgress?.('scoring')
    return await sendPlanWithWeather({ ...body, weather }, signal)
  }
}

/** The second request, with the browser's weather. A second WEATHER_NEEDED is not answered again. */
async function sendPlanWithWeather(body: PlanRequest, signal?: AbortSignal): Promise<PlanResponse> {
  try {
    return await sendPlan(body, signal)
  } catch (error) {
    if (error instanceof ApiError && error.code === 'WEATHER_NEEDED') {
      throw new ApiError('UPSTREAM_ERROR', 'The server could not use the weather your browser downloaded. Please try again.', {
        status: error.status ?? undefined,
      })
    }
    throw error
  }
}

/** The trip form fields that the server can report an error for. */
export type PlanField = 'origin' | 'destination' | 'departure_iso' | 'load_lb' | 'interval_miles'

const PLAN_FIELDS: PlanField[] = ['origin', 'destination', 'departure_iso', 'load_lb', 'interval_miles']

/**
 * The form field a server VALIDATION_ERROR belongs to, or null.
 * "origin.lat" belongs to "origin". Errors without a matching field go to the banner.
 */
export function planFieldOf(error: ApiError | null): PlanField | null {
  if (!error || error.code !== 'VALIDATION_ERROR' || !error.field) return null
  const top = error.field.split('.')[0]
  return PLAN_FIELDS.find((field) => field === top) ?? null
}
