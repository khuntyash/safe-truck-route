// The content of the popup that opens when a checkpoint dot is clicked.
import { formatValue } from '../format'
import { riskColor } from '../riskColors'
import { routeColor, routeLetter } from '../routeColors'
import { formatDateTime } from '../time'
import type { Checkpoint, Route } from '../types'

interface CheckpointPopupProps {
  route: Route
  checkpoint: Checkpoint
}

export default function CheckpointPopup({ route, checkpoint }: CheckpointPopupProps) {
  const color = riskColor(checkpoint.risk)
  const lastIndex = route.checkpoints.length - 1
  let place = `Checkpoint ${checkpoint.idx + 1} of ${lastIndex + 1}`
  if (checkpoint.idx === 0) place = 'Start'
  if (checkpoint.idx === lastIndex) place = 'Destination'

  return (
    <div className="cp-popup">
      <div className="cp-popup__head">
        <span className="route-chip" style={{ background: routeColor(route) }}>
          {routeLetter(route)}
        </span>
        <span className="cp-popup__title">
          {place} · mile {checkpoint.mile.toFixed(1)}
        </span>
      </div>

      <div className="cp-popup__eta">ETA {formatDateTime(checkpoint.eta_iso)}</div>

      <div className="cp-popup__risk" style={{ borderColor: color }}>
        <span className="risk-dot" style={{ background: color }} />
        <strong>{checkpoint.risk_label}</strong>
        {checkpoint.limiting.length > 0 && (
          <span className="cp-popup__limiting">limited by {checkpoint.limiting.join(' + ')}</span>
        )}
      </div>

      {checkpoint.no_data ? (
        <p className="cp-popup__nodata">No forecast data for this place and time.</p>
      ) : (
        <dl className="cp-popup__values">
          <dt>Wind</dt>
          <dd>{formatValue(checkpoint.wind_mph, 1)} mph</dd>
          <dt>Gust <span className="muted">(not scored)</span></dt>
          <dd>{formatValue(checkpoint.gust_mph, 1)} mph</dd>
          <dt>Rain</dt>
          <dd>{formatValue(checkpoint.rain_in_hr, 2)} in/hr</dd>
          <dt>Snow</dt>
          <dd>{formatValue(checkpoint.snow_in_hr, 2)} in/hr</dd>
        </dl>
      )}

      {checkpoint.load_rule && <p className="cp-popup__rule">Load rule: {checkpoint.load_rule}</p>}
    </div>
  )
}
