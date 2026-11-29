// One card per route, in rank order (best first). Clicking a card selects the
// route on the map and zooms to it.
import { NO_DATA_COLOR, RISK_LEVELS } from '../riskColors'
import { routeColor, routeLetter } from '../routeColors'
import { formatDateTime, formatDuration } from '../time'
import type { PlanResponse, Route, RouteStats } from '../types'

interface RouteCardsProps {
  plan: PlanResponse
  selectedRouteId: number | null
  onSelectRoute: (route: Route) => void
}

/** Miles per level in the order Low, Moderate, High, Severe, No Travel. */
function milesByLevel(stats: RouteStats): number[] {
  return [stats.low_miles, stats.moderate_miles, stats.high_miles, stats.severe_miles, stats.no_travel_miles]
}

function formatMiles(miles: number): string {
  return `${miles.toFixed(1)} mi`
}

/**
 * A thin bar that shows how many miles of the route are at each risk level.
 * It is a <span> (styled as flex), because a <button> may only hold inline content.
 */
function RiskBar({ stats }: { stats: RouteStats }) {
  const parts = RISK_LEVELS.map((info, index) => ({
    label: info.label,
    color: info.color,
    miles: milesByLevel(stats)[index],
  }))
  parts.push({ label: 'No data', color: NO_DATA_COLOR, miles: stats.unknown_miles })

  let total = 0
  for (const part of parts) total += part.miles
  const summary = parts
    .filter((part) => part.miles > 0)
    .map((part) => `${part.label} ${formatMiles(part.miles)}`)
    .join(', ')

  return (
    <span className="risk-bar" role="img" aria-label={`Miles by risk: ${summary}`}>
      {total > 0 &&
        parts
          .filter((part) => part.miles > 0)
          .map((part) => (
            <span
              key={part.label}
              className="risk-bar__part"
              style={{ width: `${(part.miles / total) * 100}%`, background: part.color }}
              title={`${part.label}: ${formatMiles(part.miles)}`}
            />
          ))}
    </span>
  )
}

/** One number in the stats grid, e.g. "Severe 75.0 mi". Zero values are dimmed. */
function Stat({ label, color, miles }: { label: string; color: string; miles: number }) {
  return (
    <span className={miles > 0 ? 'stat' : 'stat stat--zero'}>
      <span className="stat__label">
        <span className="risk-dot" style={{ background: color }} />
        {label}
      </span>
      <span className="stat__value">{formatMiles(miles)}</span>
    </span>
  )
}

function RouteCard({
  route,
  plan,
  selected,
  onSelect,
}: {
  route: Route
  plan: PlanResponse
  selected: boolean
  onSelect: () => void
}) {
  const { stats } = route
  const className = ['route-card', selected && 'route-card--selected', route.recommended && 'route-card--recommended']
    .filter(Boolean)
    .join(' ')

  return (
    <button type="button" className={className} aria-pressed={selected} onClick={onSelect}>
      <span className="route-card__head">
        <span className="route-chip" style={{ background: routeColor(route) }}>
          {routeLetter(route)}
        </span>
        <span className="route-card__name">{route.label}</span>
        {route.recommended && <span className="badge badge--recommended">Recommended</span>}
        <span className="route-card__rank">#{route.rank}</span>
      </span>

      {route.recommended && <span className="route-card__reason">{plan.recommendation.reason}</span>}

      <span className="route-card__metrics">
        <span>
          <span className="metric__label">Distance</span>
          <span className="metric__value">{formatMiles(route.distance_mi)}</span>
        </span>
        <span>
          <span className="metric__label">Drive time</span>
          <span className="metric__value">{formatDuration(route.duration_s)}</span>
        </span>
        <span>
          <span className="metric__label">Arrives</span>
          <span className="metric__value">{formatDateTime(route.arrival_iso)}</span>
          {route.rest_s > 0 && (
            <span className="metric__note">incl. {formatDuration(route.rest_s)} rest breaks</span>
          )}
        </span>
      </span>

      <RiskBar stats={stats} />

      <span className="route-card__stats">
        <Stat label="No Travel" color={RISK_LEVELS[4].color} miles={stats.no_travel_miles} />
        <Stat label="Severe" color={RISK_LEVELS[3].color} miles={stats.severe_miles} />
        <Stat label="High" color={RISK_LEVELS[2].color} miles={stats.high_miles} />
        <Stat label="Moderate" color={RISK_LEVELS[1].color} miles={stats.moderate_miles} />
        <Stat label="No data" color={NO_DATA_COLOR} miles={stats.unknown_miles} />
      </span>

      <span className="route-card__foot">
        <span>
          Average risk <strong>{stats.avg_risk === null ? 'n/a' : stats.avg_risk.toFixed(1)}</strong>
          <span className="muted"> / 4</span>
        </span>
        {plan.request.depart_now && <span className="muted">Departing now</span>}
        {route.source === 'via_waypoint' && route.via && (
          <span className="muted">
            Detour via {route.via.lat.toFixed(2)}, {route.via.lon.toFixed(2)}
          </span>
        )}
      </span>
    </button>
  )
}

export default function RouteCards({ plan, selectedRouteId, onSelectRoute }: RouteCardsProps) {
  const ranked = [...plan.routes].sort((a, b) => a.rank - b.rank)
  return (
    <ul className="route-cards" aria-label="Route options">
      {ranked.map((route) => (
        <li key={route.id}>
          <RouteCard
            route={route}
            plan={plan}
            selected={route.id === selectedRouteId}
            onSelect={() => onSelectRoute(route)}
          />
        </li>
      ))}
    </ul>
  )
}
