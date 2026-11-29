// Pure helpers that turn a plan into GeoJSON for the map, plus the map ids.
// No React here, so each function is easy to read and test.
import type { FeatureCollection, LineString, Point, Polygon } from 'geojson'
import type { LngLatBoundsLike, Map as MapLibreMap, PaddingOptions } from 'maplibre-gl'
import { routeColorById } from './routeColors'
import { formatDuration } from './time'
import type { Heatmap, PlanResponse, Route } from './types'

// Source ids (the slider and the hover tooltip use these too).
export const ROUTES_SOURCE_ID = 'routes'
export const ROUTE_LABELS_SOURCE_ID = 'route-labels'
export const CHECKPOINTS_SOURCE_ID = 'checkpoints'
export const ENDPOINTS_SOURCE_ID = 'endpoints'
export const WX_SOURCE_ID = 'wx-grid'

// Layer ids, listed from the bottom of the map to the top.
export const WX_FILL_LAYER_ID = 'wx-fill'
export const ROUTE_CASING_LAYER_ID = 'route-casing'
export const ROUTE_OTHER_LAYER_ID = 'route-line-other'
export const ROUTE_RECOMMENDED_LAYER_ID = 'route-line-recommended'
export const CHECKPOINTS_LAYER_ID = 'checkpoints'
// An invisible, bigger circle on top of each checkpoint dot, so it is easy to click or tap.
export const CHECKPOINTS_HIT_LAYER_ID = 'checkpoints-hit'
export const ENDPOINTS_LAYER_ID = 'endpoints'
// A text label with a short summary next to each route line.
export const ROUTE_LABELS_LAYER_ID = 'route-labels'

export interface RouteProps {
  id: number
  label: string
  recommended: boolean
  /** The route's own line color (see routeColors.ts). */
  color: string
}

export interface RouteLabelProps {
  /** The route id, so a click on the label selects the route. */
  id: number
  text: string
  color: string
  recommended: boolean
}

export interface CheckpointProps {
  routeId: number
  /** Index of the checkpoint inside its route. */
  idx: number
  /** 0-4, or -1 when there is no forecast data. */
  risk: number
}

export interface EndpointProps {
  kind: 'origin' | 'destination'
}

/** Feature id = index of the cell (the slider uses it with setFeatureState). */
export type CellProps = Record<string, never>

export function emptyCollection<G extends LineString | Point | Polygon, P>(): FeatureCollection<G, P> {
  return { type: 'FeatureCollection', features: [] }
}

/** One line per route. Feature id = route id (0, 1, 2). */
export function buildRouteFeatures(plan: PlanResponse | null): FeatureCollection<LineString, RouteProps> {
  const collection = emptyCollection<LineString, RouteProps>()
  if (!plan) return collection
  for (const route of plan.routes) {
    collection.features.push({
      type: 'Feature',
      id: route.id,
      geometry: route.geometry,
      properties: { id: route.id, label: route.label, recommended: route.recommended, color: routeColorById(route.id) },
    })
  }
  return collection
}

// Where along each route its label sits (route id 0, 1, 2). Different places,
// so the labels of routes that share a road do not cover each other.
const LABEL_FRACTIONS = [0.5, 0.38, 0.62]

/**
 * The point at a fraction (0 to 1) of a line's length. Distances use a simple
 * flat-map formula (longitude shrunk by cos(latitude)); that is good enough to
 * place a label.
 */
export function pointAlong(coordinates: [number, number][], fraction: number): [number, number] {
  const steps: number[] = []
  let total = 0
  for (let i = 1; i < coordinates.length; i++) {
    const [lon1, lat1] = coordinates[i - 1]
    const [lon2, lat2] = coordinates[i]
    const dx = (lon2 - lon1) * Math.cos((((lat1 + lat2) / 2) * Math.PI) / 180)
    const dy = lat2 - lat1
    const step = Math.sqrt(dx * dx + dy * dy)
    steps.push(step)
    total += step
  }
  if (total === 0) return coordinates[0]

  let left = total * fraction
  for (let i = 0; i < steps.length; i++) {
    if (left <= steps[i] && steps[i] > 0) {
      const f = left / steps[i]
      const [lon1, lat1] = coordinates[i]
      const [lon2, lat2] = coordinates[i + 1]
      return [lon1 + (lon2 - lon1) * f, lat1 + (lat2 - lat1) * f]
    }
    left -= steps[i]
  }
  return coordinates[coordinates.length - 1]
}

/** The two-line map label of a route, e.g. "Route B · 13 h 49 min" / "Severe 0.0 mi · High 10.0 mi". */
export function routeLabelText(route: Route): string {
  const first = `${route.label}${route.recommended ? ' (best)' : ''} · ${formatDuration(route.duration_s)}`
  const second = `Severe ${route.stats.severe_miles.toFixed(1)} mi · High ${route.stats.high_miles.toFixed(1)} mi`
  return `${first}\n${second}`
}

/** One label point per route. Feature id = route id. */
export function buildRouteLabelFeatures(plan: PlanResponse | null): FeatureCollection<Point, RouteLabelProps> {
  const collection = emptyCollection<Point, RouteLabelProps>()
  if (!plan) return collection
  for (const route of plan.routes) {
    const fraction = LABEL_FRACTIONS[route.id % LABEL_FRACTIONS.length]
    collection.features.push({
      type: 'Feature',
      id: route.id,
      geometry: { type: 'Point', coordinates: pointAlong(route.geometry.coordinates, fraction) },
      properties: {
        id: route.id,
        text: routeLabelText(route),
        color: routeColorById(route.id),
        recommended: route.recommended,
      },
    })
  }
  return collection
}

/** One point per checkpoint of every route. Feature id = running number 0, 1, 2 ... */
export function buildCheckpointFeatures(plan: PlanResponse | null): FeatureCollection<Point, CheckpointProps> {
  const collection = emptyCollection<Point, CheckpointProps>()
  if (!plan) return collection
  let featureId = 0
  for (const route of plan.routes) {
    for (const checkpoint of route.checkpoints) {
      collection.features.push({
        type: 'Feature',
        id: featureId,
        geometry: { type: 'Point', coordinates: [checkpoint.lon, checkpoint.lat] },
        properties: {
          routeId: route.id,
          idx: checkpoint.idx,
          risk: checkpoint.risk ?? -1,
        },
      })
      featureId += 1
    }
  }
  return collection
}

/** Two points: the origin and the destination. */
export function buildEndpointFeatures(plan: PlanResponse | null): FeatureCollection<Point, EndpointProps> {
  const collection = emptyCollection<Point, EndpointProps>()
  if (!plan) return collection
  const { origin, destination } = plan.request
  collection.features.push(
    {
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [origin.lon, origin.lat] },
      properties: { kind: 'origin' },
    },
    {
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [destination.lon, destination.lat] },
      properties: { kind: 'destination' },
    },
  )
  return collection
}

/**
 * One square per heatmap cell: center +/- cell_deg / 2.
 * Feature id = cell index, so risk[hour][id] is the color of this square.
 * The squares carry no risk: the color comes from feature-state (see TimeSlider).
 */
export function buildCellFeatures(heatmap: Heatmap | null): FeatureCollection<Polygon, CellProps> {
  const collection = emptyCollection<Polygon, CellProps>()
  if (!heatmap) return collection
  const half = heatmap.cell_deg / 2
  heatmap.cells.forEach(([lon, lat], index) => {
    const west = lon - half
    const east = lon + half
    const south = lat - half
    const north = lat + half
    collection.features.push({
      type: 'Feature',
      id: index,
      geometry: {
        type: 'Polygon',
        coordinates: [[[west, south], [east, south], [east, north], [west, north], [west, south]]],
      },
      properties: {},
    })
  })
  return collection
}

/** The box around some routes, as [[west, south], [east, north]]. */
export function boundsOfRoutes(routes: Route[]): LngLatBoundsLike | null {
  let west = Infinity
  let south = Infinity
  let east = -Infinity
  let north = -Infinity
  for (const route of routes) {
    for (const [lon, lat] of route.geometry.coordinates) {
      west = Math.min(west, lon)
      east = Math.max(east, lon)
      south = Math.min(south, lat)
      north = Math.max(north, lat)
    }
  }
  if (west === Infinity) return null
  return [[west, south], [east, north]]
}

/**
 * Space to keep free around the routes when we zoom to them.
 * The bottom is larger because the time slider card floats over the map there,
 * and the left is larger on a wide map because the open legend sits top-left.
 */
function fitPadding(map: MapLibreMap): PaddingOptions {
  const mapWidth = map.getContainer().clientWidth
  if (mapWidth < 700) {
    return { top: 32, right: 24, bottom: 150, left: 24 }
  }
  return { top: 56, right: 64, bottom: 190, left: 250 }
}

/** Zoom the map so that all the given routes are visible. */
export function fitToRoutes(map: MapLibreMap, routes: Route[]): void {
  const bounds = boundsOfRoutes(routes)
  if (!bounds) return
  map.fitBounds(bounds, { padding: fitPadding(map), duration: 700, maxZoom: 11 })
}
