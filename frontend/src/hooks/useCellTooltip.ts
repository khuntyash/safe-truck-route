// A small tooltip that follows the mouse over the heatmap and shows the risk,
// wind, rain and snow of the cell under it at the slider hour. On a touch
// screen there is no mouse, so a tap on a cell shows it too.
//
// It reads the values from the heatmap arrays that are already in memory, and it
// writes straight into the tooltip's DOM element (no React state), so moving the
// mouse never re-renders anything.
import { useCallback, useEffect, useRef } from 'react'
import type { RefObject } from 'react'
import type { MapMouseEvent, Map as MapLibreMap } from 'maplibre-gl'
import { formatValue } from '../format'
import {
  CHECKPOINTS_HIT_LAYER_ID,
  ENDPOINTS_LAYER_ID,
  ROUTE_CASING_LAYER_ID,
  ROUTE_LABELS_LAYER_ID,
  WX_FILL_LAYER_ID,
} from '../mapData'
import { riskColor, riskLabel } from '../riskColors'
import type { Heatmap } from '../types'

const TOOLTIP_OFFSET_PX = 14
const TOOLTIP_WIDTH_PX = 230 // about the CSS max-width; used to flip it near the right edge

// The heatmap and every layer drawn above it (top-most first). When the top-most
// feature under the mouse is not a heatmap cell (a marker, a checkpoint, a route),
// we hide the tooltip. For checkpoints we check the invisible "hit" circle: it is
// bigger than the visible dot (radius 11 vs 7 + stroke), so it covers the dot too.
const LAYERS_TO_CHECK = [
  ROUTE_LABELS_LAYER_ID,
  ENDPOINTS_LAYER_ID,
  CHECKPOINTS_HIT_LAYER_ID,
  ROUTE_CASING_LAYER_ID,
  WX_FILL_LAYER_ID,
]

export function useCellTooltip(map: MapLibreMap, heatmap: Heatmap, hourRef: RefObject<number>) {
  const boxRef = useRef<HTMLDivElement>(null)
  const titleRef = useRef<HTMLElement>(null)
  const detailRef = useRef<HTMLSpanElement>(null)
  const cellRef = useRef<number | null>(null) // index of the cell under the mouse, or null

  /** Write the text for the current cell and hour, or hide the tooltip. */
  const refresh = useCallback(() => {
    const box = boxRef.current
    const title = titleRef.current
    const detail = detailRef.current
    if (!box || !title || !detail) return

    const cell = cellRef.current
    if (cell === null) {
      box.hidden = true
      return
    }
    const hour = hourRef.current
    const risk = heatmap.risk[hour][cell]
    title.textContent = riskLabel(risk)
    box.style.borderLeftColor = riskColor(risk)
    detail.textContent =
      `Wind ${formatValue(heatmap.wind[hour][cell], 1)} mph · ` +
      `Rain ${formatValue(heatmap.rain[hour][cell], 2)} in/hr · ` +
      `Snow ${formatValue(heatmap.snow[hour][cell], 2)} in/hr`
    box.hidden = false
  }, [heatmap, hourRef])

  useEffect(() => {
    const hide = () => {
      cellRef.current = null
      refresh()
    }

    // Used for mouse moves and for clicks / taps.
    const onPointer = (event: MapMouseEvent) => {
      // While the map is being dragged, do not query features (keeps panning smooth).
      if (event.originalEvent.buttons !== 0) {
        hide()
        return
      }
      const layers = LAYERS_TO_CHECK.filter((id) => map.getLayer(id))
      // The first feature is the top-most one.
      const top = map.queryRenderedFeatures(event.point, { layers })[0]
      if (!top || top.layer.id !== WX_FILL_LAYER_ID || typeof top.id !== 'number') {
        hide()
        return
      }
      cellRef.current = top.id
      refresh()

      // Place the box next to the mouse; flip it to the left near the right edge.
      const box = boxRef.current
      if (box) {
        const mapWidth = map.getContainer().clientWidth
        let x = event.point.x + TOOLTIP_OFFSET_PX
        if (x + TOOLTIP_WIDTH_PX > mapWidth) {
          x = event.point.x - TOOLTIP_OFFSET_PX - TOOLTIP_WIDTH_PX
        }
        const y = event.point.y + TOOLTIP_OFFSET_PX
        box.style.transform = `translate(${x}px, ${y}px)`
      }
    }

    map.on('mousemove', onPointer)
    map.on('click', onPointer) // a tap on a touch screen
    map.on('mouseout', hide)
    return () => {
      map.off('mousemove', onPointer)
      map.off('click', onPointer)
      map.off('mouseout', hide)
    }
  }, [map, refresh])

  return { boxRef, titleRef, detailRef, refresh }
}
