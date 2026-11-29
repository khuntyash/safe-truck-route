// The ONE place for risk colors (docs/risk-logic.md section 2).
// Checkpoints, heatmap cells, the legend and the route cards all use this file.
import type { ExpressionSpecification } from 'maplibre-gl'
import type { RiskLabel, RiskLevel } from './types'

export interface RiskInfo {
  level: RiskLevel
  label: RiskLabel
  color: string
}

/** The five levels in order, from Low (0) to No Travel (4). */
export const RISK_LEVELS: RiskInfo[] = [
  { level: 0, label: 'Low', color: '#2e9e4f' },
  { level: 1, label: 'Moderate', color: '#e3c014' },
  { level: 2, label: 'High', color: '#f08c00' },
  { level: 3, label: 'Severe', color: '#d62828' },
  { level: 4, label: 'No Travel', color: '#6a1b9a' },
]

export const NO_DATA_COLOR = '#9e9e9e'
export const NO_DATA_LABEL: RiskLabel = 'No data'

/** Color for a level. null, undefined or -1 mean "no data" (gray). */
export function riskColor(level: number | null | undefined): string {
  const info = RISK_LEVELS.find((item) => item.level === level)
  return info ? info.color : NO_DATA_COLOR
}

/** Label for a level, e.g. 2 -> "High". null or -1 -> "No data". */
export function riskLabel(level: number | null | undefined): RiskLabel {
  const info = RISK_LEVELS.find((item) => item.level === level)
  return info ? info.label : NO_DATA_LABEL
}

/**
 * A MapLibre 'match' expression that turns a risk number into its color.
 * Example: riskColorExpression(['get', 'risk'], '#9e9e9e')
 * Any value that is not 0-4 (for example -1 for no data) gets the fallback.
 */
export function riskColorExpression(
  input: ExpressionSpecification,
  fallback: string,
): ExpressionSpecification {
  return [
    'match',
    input,
    0, RISK_LEVELS[0].color,
    1, RISK_LEVELS[1].color,
    2, RISK_LEVELS[2].color,
    3, RISK_LEVELS[3].color,
    4, RISK_LEVELS[4].color,
    fallback,
  ]
}
