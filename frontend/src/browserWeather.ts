// The browser weather fallback.
//
// Open-Meteo's free API counts requests per IP address. On free hosting our
// server shares its IP with many other apps, so the server's daily quota can be
// used up. Then the server answers 409 WEATHER_NEEDED with a "weather_request":
// the points and hours it needs. This module downloads exactly that from
// Open-Meteo in the visitor's browser (so the visitor's own quota is used) and
// returns it in the shape the server expects (PlanRequest.weather).
//
// The server still decides everything else: routes, checkpoints, ETAs, risk,
// ranking and the heatmap. This file only downloads numbers.
//
// It works like the server's client (backend/planner/services/weather.py):
// - up to `chunk_size` points per GET, as comma lists in latitude= and longitude=
// - at most 2 GETs at the same time
// - the answer is a list of results in input order (a single object for one point)
// - snowfall is converted from cm to inches when Open-Meteo did not send inches
import { ApiError } from './api'
import type { BrowserWeather, LatLon, PointHours, WeatherRequest } from './types'

const CHUNK_TIMEOUT_MS = 20_000 // the same as the server (TIMEOUT_S = 20)
const PARALLEL_CHUNKS = 2
const CM_PER_INCH = 2.54
const MAX_VALUE = 500 // the server refuses values above this (and below 0)
const SECONDS_PER_HOUR = 3600

const RATE_LIMITED_MESSAGE = 'The weather service limit is used up for your network too. Please try again later.'
const NETWORK_MESSAGE = 'Could not reach the weather service (open-meteo.com).'
const TIMEOUT_MESSAGE = 'The weather service (open-meteo.com) took too long to answer.'
const BAD_ANSWER_MESSAGE = 'The weather service (open-meteo.com) sent an answer we could not read.'
const MINUTE_LIMIT_WAIT_S = 60 // Open-Meteo's per-minute limit is free again after a minute

/** The five hourly fields we read, and their names in the Open-Meteo answer. */
const FIELDS = [
  { key: 'wind', openMeteo: 'wind_speed_10m' },
  { key: 'gust', openMeteo: 'wind_gusts_10m' },
  { key: 'rain', openMeteo: 'rain' },
  { key: 'showers', openMeteo: 'showers' },
  { key: 'snow', openMeteo: 'snowfall' },
] as const

type FieldKey = (typeof FIELDS)[number]['key']

/** The hourly values of one point, one list per field. */
type PointSeries = Record<FieldKey, (number | null)[]>

/** The part of one Open-Meteo result that we read. Everything is optional: we check it. */
interface OpenMeteoResult {
  hourly?: Record<string, unknown>
  hourly_units?: Record<string, unknown>
}

/** Split a list into pieces of at most `size` items. */
function splitIntoChunks<T>(items: T[], size: number): T[][] {
  const chunks: T[][] = []
  for (let start = 0; start < items.length; start += size) {
    chunks.push(items.slice(start, start + size))
  }
  return chunks
}

/** The GET URL for one chunk: the server's params plus latitude/longitude comma lists. */
function chunkUrl(request: WeatherRequest, points: LatLon[]): string {
  const query = new URLSearchParams()
  for (const [name, value] of Object.entries(request.open_meteo.params)) {
    query.set(name, String(value))
  }
  // 4 decimals, like the server (f"{lat:.4f}").
  query.set('latitude', points.map(([lat]) => lat.toFixed(4)).join(','))
  query.set('longitude', points.map(([, lon]) => lon.toFixed(4)).join(','))
  return `${request.open_meteo.url}?${query.toString()}`
}

/** Read the body as JSON, or null when it is not JSON. */
async function readJson(response: Response): Promise<unknown> {
  const text = await response.text()
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

/** The error for an Open-Meteo 429 answer. Its JSON "reason" says which limit was hit. */
function rateLimitError(body: unknown): ApiError {
  let reason = ''
  if (typeof body === 'object' && body !== null && 'reason' in body && typeof body.reason === 'string') {
    reason = body.reason
  }
  // The daily limit is free again only tomorrow, so there is no countdown.
  // The per-minute limit (or an unknown reason) is free again after a minute.
  const daily = reason.toLowerCase().includes('daily')
  return new ApiError('RATE_LIMITED', RATE_LIMITED_MESSAGE, {
    retryAfterS: daily ? undefined : MINUTE_LIMIT_WAIT_S,
    fromBrowser: true,
  })
}

/**
 * Download one chunk and return its results in input order.
 * `signal` cancels it (a new plan was started, or another chunk failed).
 */
async function fetchChunk(url: string, pointCount: number, signal: AbortSignal): Promise<OpenMeteoResult[]> {
  const controller = new AbortController()
  let timedOut = false
  const timer = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, CHUNK_TIMEOUT_MS)
  const cancel = () => controller.abort()
  if (signal.aborted) controller.abort()
  signal.addEventListener('abort', cancel)

  try {
    const response = await fetch(url, { headers: { Accept: 'application/json' }, signal: controller.signal })
    const body = await readJson(response)
    if (response.status === 429) throw rateLimitError(body)
    if (!response.ok) {
      throw new ApiError('UPSTREAM_ERROR', `The weather service (open-meteo.com) answered with an error (HTTP ${response.status}).`, {
        fromBrowser: true,
      })
    }
    // One point gives a single object, several points give a list.
    const results = Array.isArray(body) ? body : [body]
    const allObjects = results.every((result) => typeof result === 'object' && result !== null)
    if (body === null || !allObjects || results.length !== pointCount) {
      throw new ApiError('UPSTREAM_ERROR', BAD_ANSWER_MESSAGE, { fromBrowser: true })
    }
    return results as OpenMeteoResult[]
  } catch (error) {
    if (error instanceof ApiError) throw error
    if (signal.aborted) throw error // cancelled: pass the AbortError on, it is not shown
    if (timedOut) throw new ApiError('TIMEOUT', TIMEOUT_MESSAGE, { fromBrowser: true })
    throw new ApiError('NETWORK', NETWORK_MESSAGE, { fromBrowser: true })
  } finally {
    window.clearTimeout(timer)
    signal.removeEventListener('abort', cancel)
  }
}

/**
 * Run the tasks with at most PARALLEL_CHUNKS of them at the same time.
 * Two "workers" each take the next task until none are left.
 * The results are in the same order as the tasks.
 */
async function runInParallel<T>(tasks: (() => Promise<T>)[]): Promise<T[]> {
  const results: T[] = new Array<T>(tasks.length)
  let next = 0
  async function worker() {
    while (next < tasks.length) {
      const index = next
      next += 1
      results[index] = await tasks[index]()
    }
  }
  const workers: Promise<void>[] = []
  for (let i = 0; i < PARALLEL_CHUNKS; i++) workers.push(worker())
  await Promise.all(workers)
  return results
}

/**
 * A number we can send to the server, or null.
 * It is NOT rounded: the server adds rain + showers first and rounds only
 * after that (docs/risk-logic.md section 4). Rounding here would round twice
 * and could change a risk level (for example rain 0.016 + showers 0.004).
 */
function cleanValue(value: unknown, divideBy: number): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  const converted = value / divideBy
  // The server refuses the whole forecast if one value is outside 0..500,
  // so a strange value becomes "no data" instead.
  if (converted < 0 || converted > MAX_VALUE) return null
  return converted
}

/**
 * The hours [start_unix, start_unix + hours * 3600) of one result.
 * Each hour is found by its time in hourly.time; a missing hour becomes null.
 */
function sliceResult(result: OpenMeteoResult, startUnix: number, hours: number): PointSeries {
  const hourly = result.hourly ?? {}
  const times = Array.isArray(hourly.time) ? hourly.time : []

  // Where each unix time is in the result's lists.
  const indexOfTime = new Map<number, number>()
  times.forEach((time, index) => {
    if (typeof time === 'number') indexOfTime.set(time, index)
  })

  // We ask for inches. A missing unit means inches; anything else is cm.
  const snowUnit = result.hourly_units?.snowfall ?? 'inch'
  const snowDivideBy = snowUnit === 'inch' ? 1 : CM_PER_INCH

  const series: PointSeries = { wind: [], gust: [], rain: [], showers: [], snow: [] }
  for (const field of FIELDS) {
    const values = hourly[field.openMeteo]
    const list = Array.isArray(values) ? values : []
    const divideBy = field.key === 'snow' ? snowDivideBy : 1
    for (let hour = 0; hour < hours; hour++) {
      const index = indexOfTime.get(startUnix + hour * SECONDS_PER_HOUR)
      series[field.key].push(index === undefined ? null : cleanValue(list[index], divideBy))
    }
  }
  return series
}

/**
 * Download the forecast the server asked for and return it as PlanRequest.weather.
 * Throws an ApiError (with fromBrowser = true) when the download fails, or the
 * browser's AbortError when `signal` cancels it.
 */
export async function fetchBrowserWeather(request: WeatherRequest, signal: AbortSignal): Promise<BrowserWeather> {
  const { points, start_unix: startUnix, hours } = request
  const chunks = splitIntoChunks(points, Math.max(1, request.open_meteo.chunk_size))

  // When one chunk fails, stop the others: the plan cannot be made anyway.
  const stopAll = new AbortController()
  const stop = () => stopAll.abort()
  if (signal.aborted) stopAll.abort()
  signal.addEventListener('abort', stop)

  // The first error is the real reason. The chunks we stop after it fail too
  // (with an AbortError), and those errors must not hide it.
  let firstError: unknown = null

  try {
    const tasks = chunks.map((chunk) => async () => {
      try {
        return await fetchChunk(chunkUrl(request, chunk), chunk.length, stopAll.signal)
      } catch (error) {
        if (firstError === null) firstError = error
        stopAll.abort()
        throw error
      }
    })

    let chunkResults: OpenMeteoResult[][]
    try {
      chunkResults = await runInParallel(tasks)
    } catch (error) {
      throw firstError ?? error
    }

    // Back to one list of results, in the same order as `points`.
    const weather: BrowserWeather = { start_unix: startUnix, hours, points, wind: [], gust: [], rain: [], showers: [], snow: [] }
    for (const results of chunkResults) {
      for (const result of results) {
        const series = sliceResult(result, startUnix, hours)
        for (const field of FIELDS) {
          const target: PointHours = weather[field.key]
          target.push(series[field.key])
        }
      }
    }
    return weather
  } finally {
    signal.removeEventListener('abort', stop)
  }
}
