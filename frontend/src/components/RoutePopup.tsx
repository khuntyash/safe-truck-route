// The content of the popup that opens when a route line (or its label) is clicked:
// the same summary as the route card, so it can be read on the map too.
import { routeColor, routeLetter } from '../routeColors'
import { formatDateTime, formatDuration } from '../time'
import type { Route } from '../types'

export default function RoutePopup({ route }: { route: Route }) {
  const { stats } = route
  return (
    <div className="cp-popup">
      <div className="cp-popup__head">
        <span className="route-chip" style={{ background: routeColor(route) }}>
          {routeLetter(route)}
        </span>
        <span className="cp-popup__title">
          {route.label} · #{route.rank}
          {route.recommended && ' · Recommended'}
        </span>
      </div>

      <div className="cp-popup__eta">Arrives {formatDateTime(route.arrival_iso)}</div>

      <dl className="cp-popup__values">
        <dt>Distance</dt>
        <dd>{route.distance_mi.toFixed(1)} mi</dd>
        <dt>Drive time</dt>
        <dd>{formatDuration(route.duration_s)}</dd>
        {route.rest_s > 0 && (
          <>
            <dt>Rest breaks</dt>
            <dd>{formatDuration(route.rest_s)}</dd>
          </>
        )}
        <dt>No Travel / Severe</dt>
        <dd>
          {stats.no_travel_miles.toFixed(1)} / {stats.severe_miles.toFixed(1)} mi
        </dd>
        <dt>High / Moderate</dt>
        <dd>
          {stats.high_miles.toFixed(1)} / {stats.moderate_miles.toFixed(1)} mi
        </dd>
        <dt>Average risk</dt>
        <dd>{stats.avg_risk === null ? 'n/a' : `${stats.avg_risk.toFixed(1)} / 4`}</dd>
      </dl>
    </div>
  )
}
