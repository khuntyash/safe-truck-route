// The page: a side panel (trip form, messages, route cards) and the map.
//
// State lives here with plain useState (no Redux):
// - plan:            the last plan from the API (or the dev sample plan)
// - selectedRouteId: the route highlighted on the map and in the cards
// - loading / error: request state
// - lastRequest:     the last plan request, so "Try again" can send it again
// - healthSlow:      true while the health ping is slow (the free server is waking up)
// - planSlow:        true while a plan request takes longer than 8 s
// - downloadingWeather: true while the browser downloads the forecast itself
//                    (the server's shared weather quota is used up, see api.ts)
// - map:             the MapLibre map, given to the slider so it can recolor cells
//                    (MapView sends a new one after "Reload map"; the slider moves to it)
// The slider hour is NOT here. It lives inside TimeSlider, so moving the slider
// never re-renders App or MapView.
import { useCallback, useEffect, useRef, useState } from 'react'
import type { Map as MapLibreMap } from 'maplibre-gl'
import './App.css'
import { ApiError, getHealth, planFieldOf, postPlan, toApiError } from './api'
import type { PlanStage } from './api'
import Legend from './components/Legend'
import MapView from './components/MapView'
import RouteCards from './components/RouteCards'
import StatusBanner from './components/StatusBanner'
import TimeSlider from './components/TimeSlider'
import TripForm from './components/TripForm'
import { fitToRoutes } from './mapData'
import { formatDateTime } from './time'
import type { PlanRequest, PlanResponse, Route } from './types'

const HEALTH_SLOW_MS = 3000 // no health answer after 3 s: the server is probably asleep
const PLAN_SLOW_MS = 8000 // a plan taking more than 8 s: show a "still working" note

function TripSummary({ plan }: { plan: PlanResponse }) {
  const { request } = plan
  const departure = request.depart_now ? 'Departing now' : `Departs ${formatDateTime(request.departure_iso)}`
  return (
    <section className="trip-summary" aria-label="Planned trip">
      <div className="trip-summary__places">
        <span>{request.origin.label}</span>
        <span className="trip-summary__arrow" aria-hidden="true">
          →
        </span>
        <span>{request.destination.label}</span>
      </div>
      <div className="trip-summary__details">
        <span>{departure}</span>
        <span>{request.load_lb.toLocaleString('en-US')} lb load</span>
        <span>Checkpoints every {request.interval_miles} mi</span>
      </div>
      {/* Only shown on phones, where the map is below the panel. */}
      <a className="jump-to-map" href="#map">
        View on map ↓
      </a>
    </section>
  )
}

function CardsSkeleton() {
  return (
    <div className="skeleton-list" role="status" aria-label="Planning routes">
      <div className="skeleton-card" />
      <div className="skeleton-card" />
      <div className="skeleton-card" />
    </div>
  )
}

function HowItWorks() {
  return (
    <section className="empty-state" aria-labelledby="how-it-works-title">
      <h2 id="how-it-works-title">How it works</h2>
      <ol className="steps">
        <li>
          <span className="steps__number">1</span>
          <span>
            <strong>Enter your trip.</strong> Start, destination, departure time and load weight.
          </span>
        </li>
        <li>
          <span className="steps__number">2</span>
          <span>
            <strong>We check the weather on the way.</strong> Up to 3 truck routes, with a check every 10, 25 or
            50 miles at the time the truck gets there.
          </span>
        </li>
        <li>
          <span className="steps__number">3</span>
          <span>
            <strong>You get the safest route.</strong> Wind, rain and snow risk for every route, the safest one
            recommended, and a 48-hour weather map.
          </span>
        </li>
      </ol>
    </section>
  )
}

export default function App() {
  const [plan, setPlan] = useState<PlanResponse | null>(null)
  // Goes up by one for every new plan. Used as the slider's key, so the slider
  // starts fresh (on the departure hour) for each plan.
  const [planVersion, setPlanVersion] = useState(0)
  const [selectedRouteId, setSelectedRouteId] = useState<number | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const [lastRequest, setLastRequest] = useState<PlanRequest | null>(null)
  const [healthSlow, setHealthSlow] = useState(false)
  const [planSlow, setPlanSlow] = useState(false)
  const [downloadingWeather, setDownloadingWeather] = useState(false)
  // Cancels the plan request that is running, when a new one starts.
  const planController = useRef<AbortController | null>(null)
  const [map, setMap] = useState<MapLibreMap | null>(null)

  // Wake the server as soon as the page opens (free hosting sleeps when idle).
  // If it has not answered after 3 s, show the "waking up" notice until it does.
  useEffect(() => {
    const controller = new AbortController()
    const slowTimer = window.setTimeout(() => setHealthSlow(true), HEALTH_SLOW_MS)
    getHealth(controller.signal)
      .catch(() => {
        // Ignore: if the server is really down, the plan request will say so.
      })
      .finally(() => {
        window.clearTimeout(slowTimer)
        if (!controller.signal.aborted) setHealthSlow(false)
      })
    return () => {
      controller.abort()
      window.clearTimeout(slowTimer)
    }
  }, [])

  const showPlan = useCallback((next: PlanResponse) => {
    setPlan(next)
    setPlanVersion((version) => version + 1)
    setSelectedRouteId(next.recommendation.route_id) // start with the recommended route
    setError(null)
  }, [])

  async function runPlan(request: PlanRequest) {
    // A new plan replaces one that is still running (for example one whose
    // weather the browser is still downloading): cancel the old one.
    planController.current?.abort()
    const controller = new AbortController()
    planController.current = controller

    setLastRequest(request)
    setLoading(true)
    setError(null)
    setDownloadingWeather(false)
    const slowTimer = window.setTimeout(() => setPlanSlow(true), PLAN_SLOW_MS)
    const onProgress = (stage: PlanStage) => {
      if (!controller.signal.aborted) setDownloadingWeather(stage === 'browser_weather')
    }
    try {
      const next = await postPlan(request, onProgress, controller.signal)
      if (!controller.signal.aborted) showPlan(next)
    } catch (caught) {
      // A cancelled plan was replaced by a newer one: say nothing about it.
      if (!controller.signal.aborted) setError(toApiError(caught))
    } finally {
      window.clearTimeout(slowTimer)
      // Only the newest plan may end the loading state.
      if (planController.current === controller) {
        planController.current = null
        setPlanSlow(false)
        setDownloadingWeather(false)
        setLoading(false)
      }
    }
  }

  // A server error about one form field is shown under that field, not in the banner.
  const errorField = planFieldOf(error)
  const fieldError = error && errorField ? { id: error.id, field: errorField, message: error.message } : null
  const bannerError = fieldError ? null : error

  // The user changed the form: an old message about a field is no longer true.
  const clearFieldError = useCallback(() => {
    setError((current) => (planFieldOf(current) ? null : current))
  }, [])

  // Clicking a route line on the map: select it (no zoom).
  const selectRouteOnMap = useCallback((routeId: number) => {
    setSelectedRouteId(routeId)
  }, [])

  // Clicking a card: select the route and zoom to it.
  function selectRouteFromCard(route: Route) {
    setSelectedRouteId(route.id)
    if (map) fitToRoutes(map, [route])
  }

  // Dev only: load the synthetic sample plan (Dallas -> Denver).
  // The JSON is fetched from its own file, like an API answer, and this code
  // is removed from the production build because import.meta.env.DEV is false there.
  async function loadSamplePlan() {
    if (!import.meta.env.DEV) return
    setLoading(true)
    setError(null)
    setLastRequest(null) // "Try again" is only for real plan requests
    try {
      const { default: sampleUrl } = await import('./dev/samplePlan.json?url')
      const response = await fetch(sampleUrl)
      showPlan((await response.json()) as PlanResponse)
    } catch {
      setError(new ApiError('INTERNAL', 'Could not load the sample plan.'))
    } finally {
      setLoading(false)
    }
  }

  const retry = lastRequest && !loading ? () => void runPlan(lastRequest) : null

  return (
    <div className="app">
      <aside className="panel">
        <header className="panel__header">
          <svg className="panel__logo" viewBox="0 0 32 32" aria-hidden="true">
            <rect width="32" height="32" rx="8" fill="#1f6feb" />
            <path d="M9 23c0-4 4-5 7-6s6-3 6-7" fill="none" stroke="#fff" strokeWidth="2.4" strokeLinecap="round" />
            <circle cx="9" cy="23" r="3" fill="#fff" />
            <circle cx="22" cy="10" r="3" fill="#0f1f3d" stroke="#fff" strokeWidth="1.6" />
          </svg>
          <div>
            <h1>Safe Truck Route Planner</h1>
            <p>Compare truck routes by the weather the truck will meet on the way.</p>
          </div>
        </header>

        <TripForm
          loading={loading}
          onSubmit={(request) => void runPlan(request)}
          serverError={fieldError}
          onEdit={clearFieldError}
        />

        {import.meta.env.DEV && (
          <div className="dev-tools">
            <button type="button" className="button button--secondary button--small" onClick={loadSamplePlan} disabled={loading}>
              Load sample plan
            </button>
            <span className="muted">Dev only · Dallas → Denver · synthetic weather</span>
          </div>
        )}

        {/* After an error, the old plan's status banner is hidden: it is about
            the previous trip and could disagree with the error. */}
        <StatusBanner
          plan={loading || error ? null : plan}
          error={bannerError}
          serverWaking={healthSlow}
          planSlow={planSlow}
          downloadingWeather={downloadingWeather}
          onRetry={retry}
        />

        {loading && <CardsSkeleton />}

        {!loading && plan && (
          <>
            {error && <p className="muted previous-plan-note">Showing your previous plan.</p>}
            <TripSummary plan={plan} />
            <RouteCards plan={plan} selectedRouteId={selectedRouteId} onSelectRoute={selectRouteFromCard} />
          </>
        )}

        {!loading && !plan && <HowItWorks />}
      </aside>

      <main className="map-area" id="map" aria-label="Map">
        <MapView plan={plan} selectedRouteId={selectedRouteId} onSelectRoute={selectRouteOnMap} onMapLoad={setMap} />
        <Legend />
        {plan && plan.heatmap && map && <TimeSlider key={planVersion} map={map} heatmap={plan.heatmap} />}
        {plan && !plan.heatmap && (
          <div className="map-card slider-card slider-card--empty" role="status">
            The weather heatmap is not available for this plan. See the note in the side panel.
          </div>
        )}
      </main>
    </div>
  )
}
