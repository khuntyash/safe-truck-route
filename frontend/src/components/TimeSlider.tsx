// The 0-48 hour forecast slider for the heatmap, with a play button.
//
// Why it is fast: this component is the ONLY thing that re-renders when the
// hour changes, and it only shows a label and the slider. The map is recolored
// by useHeatmapHour with setFeatureState (no React render of MapView, no setData,
// no network request).
import { useCallback, useEffect, useRef, useState } from 'react'
import type { Map as MapLibreMap } from 'maplibre-gl'
import { useCellTooltip } from '../hooks/useCellTooltip'
import { useHeatmapHour } from '../hooks/useHeatmapHour'
import { useHeatmapMode } from '../hooks/useHeatmapMode'
import { HEATMAP_MODES, modeInfo, type HeatmapMode } from '../heatmapModes'
import { formatSliderLabel } from '../time'
import type { Heatmap } from '../types'

const PLAY_STEP_MS = 300 // one forecast hour every 300 ms
const SCALE_HOURS = [0, 12, 24, 36, 48]


interface TimeSliderProps {
  map: MapLibreMap
  heatmap: Heatmap
  /** What the squares show. Kept in App, so the choice stays for the next plan. */
  mode: HeatmapMode
  onModeChange: (mode: HeatmapMode) => void
}

/** Near the ends, a centered label would stick out of the card, so we align it to the side. */
function markAlign(hour: number, maxHour: number): 'start' | 'center' | 'end' {
  const fraction = hour / maxHour
  if (fraction < 0.12) return 'start'
  if (fraction > 0.88) return 'end'
  return 'center'
}

/** Left position of a mark for an hour, lined up with the slider thumb (see .slider CSS). */
function markPosition(hour: number, maxHour: number): string {
  const fraction = hour / maxHour
  return `calc(var(--thumb-size) / 2 + (100% - var(--thumb-size)) * ${fraction})`
}

export default function TimeSlider({ map, heatmap, mode, onModeChange }: TimeSliderProps) {
  const maxHour = heatmap.hours - 1 // 48
  const startName = heatmap.window_start // "now", or "departure" for a departure more than 48 h away
  const departureHour = heatmap.departure_offset_h
  const startHour = departureHour ?? 0 // start on the departure hour when we know it

  // React state: only what is shown in this small card.
  const [hour, setHour] = useState(startHour)
  const [playing, setPlaying] = useState(false)
  // While a drag pauses playback, this removes the window listeners that wait for
  // the end of the drag. null when no drag is waiting.
  const stopWaitingForDragEndRef = useRef<(() => void) | null>(null)

  const { hourRef, showHour } = useHeatmapHour(map, heatmap, startHour)
  useHeatmapMode(map, mode)
  const {
    boxRef: tooltipBoxRef,
    titleRef: tooltipTitleRef,
    detailRef: tooltipDetailRef,
    refresh: refreshTooltip,
  } = useCellTooltip(map, heatmap, hourRef)

  const goToHour = useCallback(
    (next: number) => {
      showHour(next) // map: one animation frame, setFeatureState
      refreshTooltip() // hover tooltip: new hour's values
      setHour(next) // label: React state
    },
    [showHour, refreshTooltip],
  )

  // Play: move one hour every 300 ms and loop back to 0 after the last hour.
  useEffect(() => {
    if (!playing) return
    const timer = window.setInterval(() => {
      const next = hourRef.current >= maxHour ? 0 : hourRef.current + 1
      goToHour(next)
    }, PLAY_STEP_MS)
    return () => window.clearInterval(timer)
  }, [playing, maxHour, goToHour, hourRef])

  // If the slider is removed (new plan) during a drag, remove the window listeners too.
  useEffect(() => {
    return () => stopWaitingForDragEndRef.current?.()
  }, [])

  // Pause while the user drags the thumb, and play again when they let go.
  // We listen on window because the mouse can be released outside the slider.
  // 'pointercancel' fires instead of 'pointerup' when the browser takes over the
  // touch (for example the swipe becomes a page scroll).
  function handlePointerDown() {
    if (!playing) return
    setPlaying(false)

    function stopWaiting() {
      window.removeEventListener('pointerup', resume)
      window.removeEventListener('pointercancel', resume)
      stopWaitingForDragEndRef.current = null
    }
    function resume() {
      stopWaiting()
      setPlaying(true)
    }
    window.addEventListener('pointerup', resume)
    window.addEventListener('pointercancel', resume)
    stopWaitingForDragEndRef.current = stopWaiting
  }

  function handleChange(next: number) {
    // A keyboard change while playing stops playing (the user took control).
    if (playing) setPlaying(false)
    goToHour(next)
  }

  const label = formatSliderLabel(heatmap.start_iso, hour, startName)
  const info = modeInfo(mode)

  return (
    <>
      <div className="map-card slider-card">
        <div className="slider-card__top">
          <button
            type="button"
            className="play-button"
            onClick={() => setPlaying(!playing)}
            aria-label={playing ? 'Pause forecast animation' : 'Play forecast animation'}
            aria-pressed={playing}
          >
            {playing ? (
              <svg viewBox="0 0 16 16" aria-hidden="true">
                <rect x="3" y="2" width="3.5" height="12" rx="1" />
                <rect x="9.5" y="2" width="3.5" height="12" rx="1" />
              </svg>
            ) : (
              <svg viewBox="0 0 16 16" aria-hidden="true">
                <path d="M4 2.5v11a1 1 0 0 0 1.5.86l9-5.5a1 1 0 0 0 0-1.72l-9-5.5A1 1 0 0 0 4 2.5z" />
              </svg>
            )}
          </button>
          <div className="slider-card__text">
            <span className="slider-card__title">Weather heatmap</span>
            <span className="slider-card__label">{label}</span>
          </div>
          {departureHour !== null && hour !== departureHour && (
            <button type="button" className="link-button" onClick={() => handleChange(departureHour)}>
              Go to departure
            </button>
          )}
        </div>

        {startName === 'departure' && (
          <p className="slider-card__note">
            Your departure is more than 48 hours away, so this 48-hour window starts at the departure.
          </p>
        )}

        <div className="heatmap-view">
          <div className="segmented segmented--small" role="radiogroup" aria-label="Heatmap shows">
            {HEATMAP_MODES.map((option) => (
              <label key={option.mode} className="segmented__option">
                <input
                  type="radio"
                  name="heatmap-mode"
                  value={option.mode}
                  checked={mode === option.mode}
                  onChange={() => onModeChange(option.mode)}
                />
                <span>{option.label}</span>
              </label>
            ))}
          </div>
          {info.stops.length > 0 && (
            <div className="heatmap-scale" aria-label={`${info.label} color scale in ${info.unit}`}>
              {info.stops.map((stop) => (
                <span key={stop.value} className="heatmap-scale__stop">
                  <span className="heatmap-scale__swatch" style={{ background: stop.color }} />
                  {stop.label}
                </span>
              ))}
              <span className="heatmap-scale__unit">{info.unit}</span>
            </div>
          )}
        </div>

        <div className="slider">
          {departureHour !== null && (
            <span
              className={`slider__departure slider__departure--${markAlign(departureHour, maxHour)}`}
              style={{ left: markPosition(departureHour, maxHour) }}
              title={`Departure: ${formatSliderLabel(heatmap.start_iso, departureHour, startName)}`}
            >
              Departure
            </span>
          )}
          <input
            type="range"
            min={0}
            max={maxHour}
            step={1}
            value={hour}
            onChange={(event) => handleChange(Number(event.target.value))}
            onPointerDown={handlePointerDown}
            aria-label="Forecast hour"
            aria-valuetext={label}
          />
          <div className="slider__scale" aria-hidden="true">
            {SCALE_HOURS.map((mark) => (
              <span key={mark} style={{ left: markPosition(mark, maxHour) }}>
                {mark === 0 ? startName : `+${mark} h`}
              </span>
            ))}
          </div>
        </div>
      </div>

      {/* Hover tooltip for heatmap cells. Its text is written by useCellTooltip. */}
      <div ref={tooltipBoxRef} className="cell-tooltip" hidden>
        <strong ref={tooltipTitleRef} />
        <span ref={tooltipDetailRef} />
      </div>
    </>
  )
}
