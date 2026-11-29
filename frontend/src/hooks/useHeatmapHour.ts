// Paints the heatmap for one forecast hour, without React re-renders.
//
// How it works (README section 8, "Performance notes"):
// 1. showHour(h) only writes h into a ref and asks for ONE animation frame.
//    Many slider events in the same frame still give one paint.
// 2. In that frame we loop over the cells and call
//    map.setFeatureState({source: 'wx-grid', id: i}, {r: risk[h][i]}).
//    The fill layer reads "r" to pick the color. No setData, no network.
// 3. If the hour did not change since the last paint, the frame does nothing.
// 4. When a new plan arrives, or the map (re)loads the cell data, we paint again.
import { useCallback, useEffect, useRef } from 'react'
import type { MapSourceDataEvent, Map as MapLibreMap } from 'maplibre-gl'
import { WX_SOURCE_ID } from '../mapData'
import type { Heatmap } from '../types'

const NOTHING_PAINTED = -1

export function useHeatmapHour(map: MapLibreMap, heatmap: Heatmap, startHour: number) {
  const wantedHourRef = useRef(startHour) // the hour the user picked
  const paintedHourRef = useRef(NOTHING_PAINTED) // the hour that is on the map now
  const frameRef = useRef<number | null>(null) // the pending animation frame, if any

  const paint = useCallback(() => {
    frameRef.current = null
    const hour = wantedHourRef.current
    if (hour === paintedHourRef.current) return // nothing changed: skip the work
    if (!map.getSource(WX_SOURCE_ID)) return // the map style is not ready yet

    const row = heatmap.risk[hour]
    for (let i = 0; i < row.length; i++) {
      map.setFeatureState({ source: WX_SOURCE_ID, id: i }, { r: row[i] })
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
