// Messages above the route cards: the "waking up" notice, request errors,
// the "synthetic weather" notice, the recommendation status, server warnings
// and a note when the browser downloaded the weather (the fallback in src/api.ts).
//
// Screen readers: the "working" notice is role="status" and the error is
// role="alert". The wrapper itself is not a live region, so an error is not
// read twice.
import { useEffect, useState } from 'react'
import type { ApiError } from '../api'
import type { ApiErrorCode, PlanResponse, RecommendationStatus } from '../types'

interface StatusBannerProps {
  plan: PlanResponse | null
  error: ApiError | null
  /** True while the free server is still waking up (the health ping is slow). */
  serverWaking: boolean
  /** True while a plan request is taking a long time. */
  planSlow: boolean
  /** True while the browser downloads the forecast itself (the server's weather quota is used up). */
  downloadingWeather: boolean
  /** Sends the last plan request again, or null when there is nothing to repeat. */
  onRetry: (() => void) | null
}

const WAKING_MESSAGE = 'Waking up the free server, this can take up to 1 minute.'
// A long plan on a server that answered the health ping: we do not know it was
// asleep (it may have gone to sleep again while the page was open), so we say both.
const SLOW_PLAN_MESSAGE = 'Still checking the weather along the routes. If the server was asleep, this can take up to 1 minute.'
const DOWNLOADING_WEATHER_MESSAGE = 'Downloading the weather forecast in your browser...'
const BROWSER_WEATHER_NOTE =
  "Weather was downloaded by your browser from Open-Meteo, because the server's shared weather quota was used up."
// The title for every error of the browser's own weather download. Its message says what went wrong.
const BROWSER_WEATHER_ERROR_TITLE = 'Could not download the weather forecast.'

// A readable title for each error code (the codes come from backend/planner/errors.py).
// The server message is shown under it when it adds something.
const ERROR_TITLES: Record<ApiErrorCode, string> = {
  VALIDATION_ERROR: 'Please check the trip details.',
  NO_ROUTE: 'No truck route found between these places.',
  RATE_LIMITED: 'The routing or weather service is busy.', // our own throttle (429) has its own title below
  UPSTREAM_ERROR: 'Routing or weather service unavailable. Please try again.',
  NETWORK: 'Cannot reach the server.',
  TIMEOUT: 'The server took too long to answer.',
  INTERNAL: 'Something went wrong.',
  NOT_FOUND: 'Something went wrong.',
  BAD_REQUEST: 'The request was not accepted.',
  // Normally never shown: postPlan() answers it by downloading the weather in the browser.
  WEATHER_NEEDED: 'The server could not get the weather forecast.',
}

// Extra help when the server message would only repeat the title.
const ERROR_HELP: Partial<Record<ApiErrorCode, string>> = {
  NETWORK: 'Check your internet connection and try again.',
  TIMEOUT: 'The server may be busy. Please try again.',
  INTERNAL: 'Please try again in a moment.',
  NO_ROUTE: 'Try places that are on the road network, for example two cities.',
}

// Errors where sending the same request again can work.
const RETRYABLE: ApiErrorCode[] = ['RATE_LIMITED', 'UPSTREAM_ERROR', 'NETWORK', 'TIMEOUT', 'INTERNAL', 'WEATHER_NEEDED']

const STATUS_TEXT: Record<RecommendationStatus, { tone: 'ok' | 'caution' | 'danger'; title: string }> = {
  ok: { tone: 'ok', title: 'Good to go: no High, Severe or No Travel weather on the recommended route.' },
  caution: { tone: 'caution', title: 'Drive with caution: the recommended route has risky weather or missing data.' },
  no_safe_route: { tone: 'danger', title: 'No safe route: every route has No Travel miles. Consider another departure time.' },
}

/** The title for an error. Our own throttle (HTTP 429) and a busy upstream service (503) read differently. */
function errorTitle(error: ApiError): string {
  if (error.fromBrowser) return BROWSER_WEATHER_ERROR_TITLE
  if (error.code === 'RATE_LIMITED' && error.status === 429) {
    return 'Too many plans from your network.'
  }
  return ERROR_TITLES[error.code]
}

/** The second line of an error: the server message, unless it only repeats the title. */
function errorDetail(error: ApiError): string {
  if (error.fromBrowser) return error.message // our own text, written for the user
  const help = ERROR_HELP[error.code]
  if (error.code === 'RATE_LIMITED') return '' // the countdown replaces the server's "Try again in N s"
  if (error.code === 'NETWORK' || error.code === 'TIMEOUT') return help ?? ''
  const sameAsTitle = error.message.trim().toLowerCase() === errorTitle(error).toLowerCase()
  if (sameAsTitle || error.message.trim() === '') return help ?? ''
  return error.message
}

/**
 * "Try again in N s" that counts down every second, then a "Try again" button.
 * It is remounted for every new error (key = error id), so the count starts fresh.
 */
function RetryCountdown({ seconds, onRetry }: { seconds: number; onRetry: (() => void) | null }) {
  const [left, setLeft] = useState(seconds)

  useEffect(() => {
    if (left <= 0) return
    const timer = window.setTimeout(() => setLeft(left - 1), 1000)
    return () => window.clearTimeout(timer)
  }, [left])

  return (
    <div className="banner__actions">
      {/* aria-live="off": do not read the number out loud every second. */}
      <span aria-live="off">{left > 0 ? `Try again in ${left} s.` : 'You can try again now.'}</span>
      {onRetry && (
        <button type="button" className="button button--small button--danger" onClick={onRetry} disabled={left > 0}>
          Try again
        </button>
      )}
    </div>
  )
}

function ErrorBanner({ error, onRetry }: { error: ApiError; onRetry: (() => void) | null }) {
  const detail = errorDetail(error)
  const canRetry = onRetry !== null && RETRYABLE.includes(error.code)
  // Open-Meteo's daily limit in the browser is free again only tomorrow: no countdown for it.
  const dailyLimitInBrowser = error.fromBrowser && error.retryAfterS === null
  const showCountdown = error.code === 'RATE_LIMITED' && !dailyLimitInBrowser

  return (
    <div className="banner banner--danger" role="alert">
      <strong>{errorTitle(error)}</strong>
      {detail && <span>{detail}</span>}
      {showCountdown ? (
        <RetryCountdown key={error.id} seconds={error.retryAfterS ?? 30} onRetry={canRetry ? onRetry : null} />
      ) : (
        canRetry && (
          <div className="banner__actions">
            <button type="button" className="button button--small button--danger" onClick={onRetry}>
              Try again
            </button>
          </div>
        )
      )}
    </div>
  )
}

export default function StatusBanner({ plan, error, serverWaking, planSlow, downloadingWeather, onRetry }: StatusBannerProps) {
  let notice: string | null = null
  if (serverWaking) notice = WAKING_MESSAGE
  else if (downloadingWeather) notice = DOWNLOADING_WEATHER_MESSAGE
  else if (planSlow) notice = SLOW_PLAN_MESSAGE

  return (
    <div className="banners">
      {notice && (
        <div className="banner banner--info" role="status">
          <span className="banner__row">
            <span className="spinner spinner--brand" aria-hidden="true" />
            <strong>{notice}</strong>
          </span>
        </div>
      )}

      {error && <ErrorBanner key={error.id} error={error} onRetry={onRetry} />}

      {plan?.synthetic_weather && (
        <div className="banner banner--synthetic">
          <strong>Synthetic weather (dev mode)</strong>
          <span>These forecasts are made up for testing. Do not use them to plan a real trip.</span>
        </div>
      )}

      {plan && (
        <div className={`banner banner--${STATUS_TEXT[plan.recommendation.status].tone}`} role="status">
          <strong>{STATUS_TEXT[plan.recommendation.status].title}</strong>
        </div>
      )}

      {plan && plan.warnings.length > 0 && (
        <div className="banner banner--caution">
          <strong>Note</strong>
          <ul>
            {plan.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </div>
      )}

      {plan?.weather_source === 'browser' && <p className="muted weather-source-note">{BROWSER_WEATHER_NOTE}</p>}
    </div>
  )
}
