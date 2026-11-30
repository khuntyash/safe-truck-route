// What the heatmap squares show: the risk level (default), or the raw wind,
// rain or snow forecast. On a calm day every square is "Low" and the risk view
// is one flat color; the raw views still show how the weather changes.
//
// Each square keeps all four values for the slider hour in its feature-state
// (r, w, p, s; see useHeatmapHour). Switching the view only swaps the fill
// layer's paint expressions (map.setPaintProperty): no new data, no network,
// no React render of the map.
//
// The color stops of the raw views are the brief's thresholds, so a darker
// color means a higher risk level for that variable.
import type { ExpressionSpecification } from 'maplibre-gl'
import { riskColorExpression } from './riskColors'

export type HeatmapMode = 'risk' | 'wind' | 'rain' | 'snow'

/** One stop of a color scale: from this value on, the square gets this color. */
export interface ScaleStop {
  value: number
  color: string
  label: string
}

interface ModeInfo {
  mode: HeatmapMode
  label: string
  /** The feature-state key that holds this variable for the slider hour. */
  stateKey: 'r' | 'w' | 'p' | 's'
  unit: string
  /** Stops for the raw views (empty for the risk view, which uses the risk colors). */
  stops: ScaleStop[]
}

export const HEATMAP_MODES: ModeInfo[] = [
  { mode: 'risk', label: 'Risk', stateKey: 'r', unit: '', stops: [] },
  {
    mode: 'wind',
    label: 'Wind',
    stateKey: 'w',
    unit: 'mph',
    stops: [
      { value: 0, color: '#eff6ff', label: '0' },
      { value: 12, color: '#bfdbfe', label: '12' },
      { value: 25, color: '#60a5fa', label: '25' },
      { value: 35, color: '#2563eb', label: '35' },
      { value: 45, color: '#1e3a8a', label: '45' },
      { value: 55, color: '#0b1640', label: '55+' },
    ],
  },
  {
    mode: 'rain',
    label: 'Rain',
    stateKey: 'p',
    unit: 'in/hr',
    stops: [
      { value: 0.01, color: '#d1fae5', label: '0.01' },
      { value: 0.1, color: '#6ee7b7', label: '0.1' },
      { value: 0.25, color: '#10b981', label: '0.25' },
      { value: 0.5, color: '#047857', label: '0.5' },
      { value: 1, color: '#064e3b', label: '1+' },
    ],
  },
  {
    mode: 'snow',
    label: 'Snow',
    stateKey: 's',
    unit: 'in/hr',
    stops: [
      { value: 0.01, color: '#ede9fe', label: '0.01' },
      { value: 0.5, color: '#c4b5fd', label: '0.5' },
      { value: 1, color: '#8b5cf6', label: '1' },
      { value: 2, color: '#6d28d9', label: '2' },
      { value: 3, color: '#3b0764', label: '3+' },
    ],
  },
]

const TRANSPARENT = 'rgba(0, 0, 0, 0)'
// Rain or snow below this is "none": the square is not drawn at all.
const NONE_BELOW = 0.005

export function modeInfo(mode: HeatmapMode): ModeInfo {
  return HEATMAP_MODES.find((info) => info.mode === mode) ?? HEATMAP_MODES[0]
}

/** The square's value for the slider hour; -1 means no data. */
function cellValue(info: ModeInfo): ExpressionSpecification {
  return ['coalesce', ['feature-state', info.stateKey], -1]
}

/** The fill-color and fill-opacity expressions for one view. */
export function heatmapPaint(mode: HeatmapMode): { color: ExpressionSpecification; opacity: ExpressionSpecification } {
  const info = modeInfo(mode)
  const value = cellValue(info)

  if (mode === 'risk') {
    // Low squares are only a faint tint, so the corridor does not look like a
    // blocky green patch and the risky squares stand out; no data is transparent.
    return {
      color: riskColorExpression(value, TRANSPARENT),
      opacity: ['match', value, 0, 0.08, [1, 2, 3, 4], 0.5, 0],
    }
  }

  const colorStops = info.stops.flatMap((stop) => [stop.value, stop.color])
  const color: ExpressionSpecification = [
    'case',
    ['<', value, 0], TRANSPARENT,
    ['interpolate', ['linear'], value, ...colorStops],
  ] as ExpressionSpecification

  // Wind is always drawn (calm air is a value too). Rain and snow squares
  // with no precipitation are left out, so only where it rains or snows shows.
  const minimum = mode === 'wind' ? 0 : NONE_BELOW
  const opacity: ExpressionSpecification = [
    'case',
    ['<', value, minimum], 0,
    ['interpolate', ['linear'], value, info.stops[0].value, 0.3, info.stops[info.stops.length - 1].value, 0.7],
  ]
  return { color, opacity }
}
