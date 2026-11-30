// Paints the heatmap for one forecast hour, without React re-renders.
//
// How it works (README section 8, "Performance notes"):
// 1. showHour(h) only writes h into a ref and asks for ONE animation frame.
//    Many slider events in the same frame still give one paint.
// 2. In that frame we loop over the cells and call
//    map.setFeatureState({source: 'wx-grid', id: i}, {r, w, p, s}) with the
//    risk level, wind, rain and snow of hour h (-1 = no data). The fill layer
//    reads the one that the chosen view needs (heatmapModes.ts). No setData, no network.
// 3. If the hour did not change since the last paint, the frame does nothing.
// 4. When a new plan arrives, or the map (re)loads the cell data, we paint again.
import { useCallback, useEffect, useRef } from 'react'
import type { MapSourceDataEvent, Map as MapLibreMap } from 'maplibre-gl'
import { WX_SOURCE_ID } from '../mapData'
import type { Heatmap } from '../types'

const NOTHING_PAINTED = -1
const NO_DATA = -1 // a missing wind, rain or snow value

export function useHeatmapHour(map: MapLibreMap, heatmap: Heatmap, startHour: number) {
  const wantedHourRef = useRef(startHour) // the hour the user picked
  const paintedHourRef = useRef(NOTHING_PAINTED) // the hour that is on the map now
  const frameRef = useRef<number | null>(null) // the pending animation frame, if any

  const paint = useCallback(() => {
    frameRef.current = null
    const hour = wantedHourRef.current
    if (hour === paintedHourRef.current) return // nothing changed: skip the work
    if (!map.getSource(WX_SOURCE_ID)) return // the map style is not ready yet

    const risk = heatmap.risk[hour]
    const wind = heatmap.wind[hour]
    const rain = heatmap.rain[hour]
    const snow = heatmap.snow[hour]
    for (let i = 0; i < risk.length; i++) {
      map.setFeatureState(
        { source: WX_SOURCE_ID, id: i },
        { r: risk[i], w: wind[i] ?? NO_DATA, p: rain[i] ?? NO_DATA, s: snow[i] ?? NO_DATA },
      )
    }
    paintedHourRef.current = hour
  }, [map, heatmap])

  /** Show this hour on the map at the next animation frame. */
  const showHour = useCallback(
    (hour: number) => {
      wantedHourRef.current = hour
      if (frameRef.current === null) {
        frameRef.current = requestAnimationFrame(paint)
      }
    },
    [paint],
  )

  // New plan (new heatmap): clear the old cell states and paint the current hour.
  // Also paint again each time the map finishes loading new cell data, because
  // fresh data starts without feature-state.
  useEffect(() => {
    const repaint = () => {
      paintedHourRef.current = NOTHING_PAINTED
      showHour(wantedHourRef.current)
    }
    const onSourceData = (event: MapSourceDataEvent) => {
      if (event.sourceId === WX_SOURCE_ID && event.sourceDataType === 'metadata') {
        repaint()
      }
    }

    if (map.getSource(WX_SOURCE_ID)) {
      map.removeFeatureState({ source: WX_SOURCE_ID })
    }
    repaint()
    map.on('sourcedata', onSourceData)

    return () => {
      map.off('sourcedata', onSourceData)
      if (frameRef.current !== null) {
        cancelAnimationFrame(frameRef.current)
        frameRef.current = null
      }
    }
  }, [map, heatmap, showHour])

  return { hourRef: wantedHourRef, showHour }
}
