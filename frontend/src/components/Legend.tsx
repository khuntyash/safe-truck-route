// Map legend: the risk colors, the route lines and the two end points.
// It is a <details> element, so it can be folded away (keyboard friendly, no JS).
import { useState } from 'react'
import { NO_DATA_COLOR, NO_DATA_LABEL, RISK_LEVELS } from '../riskColors'
import { LEGEND_LINE_COLOR, ROUTE_COLORS } from '../routeColors'

// Explains why a checkpoint dot and the heatmap cell under it can have different colors.
const EXPLANATION =
  "Checkpoint colors use the truck's ETA at that point. " +
  'Heatmap colors show the whole corridor at the slider hour.'

const ROUTE_LETTERS = ['A', 'B', 'C']

export default function Legend() {
  // Open on wide screens; folded on phones, where the map is small.
  const [startOpen] = useState(() => window.matchMedia('(min-width: 768px)').matches)
  return (
    <details className="legend map-card" open={startOpen}>
      <summary>Legend</summary>

      <ul className="legend__list">
        {RISK_LEVELS.map((info) => (
          <li key={info.level}>
            <span className="risk-dot" style={{ background: info.color }} />
            {info.label}
          </li>
        ))}
        <li>
          <span className="risk-dot" style={{ background: NO_DATA_COLOR }} />
          {NO_DATA_LABEL}
        </li>
      </ul>

      <ul className="legend__list legend__list--lines">
        <li>
          <span className="legend__line" style={{ background: LEGEND_LINE_COLOR }} />
          Recommended
        </li>
        <li>
          <span className="legend__line legend__line--dashed" style={{ color: LEGEND_LINE_COLOR }} />
          Other route
        </li>
        <li className="legend__routes">
          {ROUTE_LETTERS.map((letter, index) => (
            <span key={letter} className="route-chip route-chip--small" style={{ background: ROUTE_COLORS[index] }}>
              {letter}
            </span>
          ))}
          Route colors
        </li>
        <li>
          <span className="legend__endpoint legend__endpoint--origin" />
          Start
        </li>
        <li>
          <span className="legend__endpoint legend__endpoint--destination" />
          Destination
        </li>
      </ul>

      <p className="legend__note">{EXPLANATION}</p>
    </details>
  )
}
