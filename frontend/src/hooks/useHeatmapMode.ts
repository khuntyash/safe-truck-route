// Applies the chosen heatmap view (risk, wind, rain or snow) to the map.
//
// It only changes the fill layer's paint (color and opacity). The values for
// every view are already in each square's feature-state (useHeatmapHour), so
// switching is instant: no new data, no network, no React render of the map.
// It runs again when the map is re-created ("Reload map"), because a new map
// starts with the default risk paint.
import { useEffect } from 'react'
import type { Map as MapLibreMap } from 'maplibre-gl'
import { heatmapPaint, type HeatmapMode } from '../heatmapModes'
import { WX_FILL_LAYER_ID } from '../mapData'

export function useHeatmapMode(map: MapLibreMap, mode: HeatmapMode) {
  useEffect(() => {
    const apply = () => {
      if (!map.getLayer(WX_FILL_LAYER_ID)) return // the map style is not ready yet
      const paint = heatmapPaint(mode)
      // Skip if it is already set, so a 'styledata' event never sets it again and again.
      if (JSON.stringify(map.getPaintProperty(WX_FILL_LAYER_ID, 'fill-color')) === JSON.stringify(paint.color)) return
      map.setPaintProperty(WX_FILL_LAYER_ID, 'fill-color', paint.color)
      map.setPaintProperty(WX_FILL_LAYER_ID, 'fill-opacity', paint.opacity)
    }
    apply()
    // If the layer was not there yet, apply once the style has loaded.
    map.on('styledata', apply)
    return () => {
      map.off('styledata', apply)
    }
  }, [map, mode])
}
