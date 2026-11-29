// Route line colors: one color per route letter (A blue, B teal, C slate), so
// the routes can be told apart on the map, and the card chips use the same
// colors. None of them is a risk color (green, yellow, orange, red, purple),
// so a route line is never read as a risk level. The recommended route is
// drawn solid and thicker; the others are dashed.
import type { Route } from './types'

export const ROUTE_COLORS = ['#1f6feb', '#0e7490', '#475569'] // Route A, B, C
export const ROUTE_CASING_COLOR = '#ffffff'
export const ENDPOINT_COLOR = '#0f1f3d' // dark navy for origin and destination
export const LEGEND_LINE_COLOR = '#334155' // neutral color for the line styles in the legend

/** The color of a route id (0 -> A blue, 1 -> B teal, 2 -> C slate). */
export function routeColorById(routeId: number): string {
  return ROUTE_COLORS[routeId % ROUTE_COLORS.length]
}

export function routeColor(route: Route): string {
  return routeColorById(route.id)
}

/** "Route B" -> "B" (for the small label chips). */
export function routeLetter(route: Route): string {
  return route.label.replace('Route ', '')
}
