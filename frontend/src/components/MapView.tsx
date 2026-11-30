// The map. Everything on it is a WebGL layer (no DOM markers), so it stays fast.
//
// Performance rules (README section 8):
// - This component is wrapped in React.memo and does NOT get the slider hour.
//   The slider recolors the heatmap with map.setFeatureState() directly, so
//   moving the slider never re-renders this component.
// - The GeoJSON for each source is built once per plan with useMemo.
// - The sources and layers are always mounted (with empty data when there is
//   no plan), so their order on the map never changes.
//
// When the map cannot draw (see MapProblem.tsx), a card is shown over it and
// "Reload map" creates only the map again (a new `key` on <Map>), not the page.
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Map, { Layer, NavigationControl, Popup, Source } from 'react-map-gl/maplibre'
import type { ErrorEvent, LayerProps, MapLayerMouseEvent, MapRef } from 'react-map-gl/maplibre'
import type { ExpressionSpecification, MapSourceDataEvent, Map as MapLibreMap } from 'maplibre-gl'
import {
  CHECKPOINTS_HIT_LAYER_ID,
  CHECKPOINTS_LAYER_ID,
  CHECKPOINTS_SOURCE_ID,
  ENDPOINTS_LAYER_ID,
  ENDPOINTS_SOURCE_ID,
  ROUTE_CASING_LAYER_ID,
  ROUTE_LABELS_LAYER_ID,
  ROUTE_LABELS_SOURCE_ID,
  ROUTE_OTHER_LAYER_ID,
  ROUTE_RECOMMENDED_LAYER_ID,
  ROUTES_SOURCE_ID,
  WX_FILL_LAYER_ID,
  WX_SOURCE_ID,
  buildCellFeatures,
  buildCheckpointFeatures,
  buildEndpointFeatures,
  buildRouteFeatures,
  buildRouteLabelFeatures,
  fitToRoutes,
} from '../mapData'
import { NO_DATA_COLOR, riskColorExpression } from '../riskColors'
import { ENDPOINT_COLOR, ROUTE_CASING_COLOR } from '../routeColors'
import type { Checkpoint, PlanResponse, Route } from '../types'
import CheckpointPopup from './CheckpointPopup'
import MapProblem from './MapProblem'
import type { MapProblemKind } from './MapProblem'
import RoutePopup from './RoutePopup'

const MAP_STYLE = 'https://tiles.openfreemap.org/styles/positron'
// A font that the basemap's glyph server has (the positron style uses it too).
const LABEL_FONT = ['Noto Sans Bold']

// Continental US.
const INITIAL_VIEW = { longitude: -98.5, latitude: 39.5, zoom: 3.4 }

// Shown next to the MapLibre / OpenStreetMap attribution (Open-Meteo asks for credit, CC BY 4.0).
const WEATHER_ATTRIBUTION =
  '<a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer">Weather data by Open-Meteo.com</a>' +
  ' (<a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a>)'

// Layers that react to clicks and show a pointer cursor. For checkpoints we use the
// invisible, bigger "hit" circle, not the small visible dot, so dots are easy to tap.
const INTERACTIVE_LAYER_IDS = [CHECKPOINTS_HIT_LAYER_ID, ROUTE_LABELS_LAYER_ID, ROUTE_CASING_LAYER_ID]

// --- Layer styles -----------------------------------------------------------

const isSelected: ExpressionSpecification = ['boolean', ['feature-state', 'selected'], false]

// Heatmap squares. The risk of each square at the slider hour is in its
// feature-state "r" (-1 or missing = no data). Opacity also comes from "r":
// Low cells are only a faint tint (0.08), so the corridor does not look like a
// blocky green patch and the risky cells stand out; Moderate and worse are 0.5;
// no data is transparent. (Our first plan used one opacity
// of 0.4 for every level; the many Low cells then hid the few risky ones.)
const cellRisk: ExpressionSpecification = ['coalesce', ['feature-state', 'r'], -1]

const wxFillLayer: LayerProps = {
  id: WX_FILL_LAYER_ID,
  type: 'fill',
  beforeId: ROUTE_CASING_LAYER_ID, // always below the route lines
  paint: {
    'fill-color': riskColorExpression(cellRisk, 'rgba(0, 0, 0, 0)'),
    'fill-opacity': ['match', cellRisk, 0, 0.08, [1, 2, 3, 4], 0.5, 0],
    'fill-outline-color': 'rgba(0, 0, 0, 0)',
  },
}

// A white line under every route, so the colored line stands out from the base map.
const routeCasingLayer: LayerProps = {
  id: ROUTE_CASING_LAYER_ID,
  type: 'line',
  layout: { 'line-join': 'round', 'line-cap': 'round' },
  paint: {
    'line-color': ROUTE_CASING_COLOR,
    'line-width': ['case', isSelected, 10, ['get', 'recommended'], 8, 6.5],
  },
}

// Non-recommended routes: each in its own color (property "color"), dashed,
// thicker when selected.
const routeOtherLayer: LayerProps = {
  id: ROUTE_OTHER_LAYER_ID,
  type: 'line',
  filter: ['!', ['get', 'recommended']],
  layout: { 'line-join': 'round', 'line-cap': 'butt' },
  paint: {
    'line-color': ['get', 'color'],
    'line-width': ['case', isSelected, 6, 3.5],
    'line-dasharray': [2, 1.5],
  },
}

// The recommended route: solid and thicker, drawn after (on top of) the other routes.
const routeRecommendedLayer: LayerProps = {
  id: ROUTE_RECOMMENDED_LAYER_ID,
  type: 'line',
  filter: ['get', 'recommended'],
  layout: { 'line-join': 'round', 'line-cap': 'round' },
  paint: {
    'line-color': ['get', 'color'],
    'line-width': ['case', isSelected, 6.5, 5.5],
  },
}

// A short summary next to each route line, in the route's color with a white halo.
// MapLibre hides a label that would cover another label, so they never pile up.
const routeLabelsLayer: LayerProps = {
  id: ROUTE_LABELS_LAYER_ID,
  type: 'symbol',
  layout: {
    'text-field': ['get', 'text'],
    'text-font': LABEL_FONT,
    'text-size': 12,
    'text-max-width': 30,
    // MapLibre tries these positions around the point and takes the first one
    // that does not cover another label, so labels sit beside the line, not on it.
    'text-variable-anchor': ['left', 'right', 'top', 'bottom'],
    'text-radial-offset': 0.9,
    'text-padding': 6,
    // The recommended route's label wins when two labels would overlap.
    'symbol-sort-key': ['case', ['get', 'recommended'], 0, 1],
  },
  paint: {
    'text-color': ['get', 'color'],
    'text-halo-color': '#ffffff',
    'text-halo-width': 2,
  },
}

// Origin (white with a navy ring) and destination (navy with a white ring).
const endpointsLayer: LayerProps = {
  id: ENDPOINTS_LAYER_ID,
  type: 'circle',
  paint: {
    'circle-radius': 8,
    'circle-color': ['match', ['get', 'kind'], 'origin', '#ffffff', ENDPOINT_COLOR],
    'circle-stroke-width': 3,
    'circle-stroke-color': ['match', ['get', 'kind'], 'origin', ENDPOINT_COLOR, '#ffffff'],
  },
}

/**
 * Checkpoint dots, colored by risk (gray for no data). The dots of the
 * selected route are bigger and drawn on top. circle-sort-key cannot read
 * feature-state, so it gets the selected route id directly.
 */
function checkpointsLayer(selectedRouteId: number | null): LayerProps {
  return {
    id: CHECKPOINTS_LAYER_ID,
    type: 'circle',
    layout: {
      'circle-sort-key': ['case', ['==', ['get', 'routeId'], selectedRouteId ?? -1], 1, 0],
    },
    paint: {
      'circle-color': riskColorExpression(['get', 'risk'], NO_DATA_COLOR),
      // Smaller dots when zoomed out, so a long trip does not turn into one thick
      // band of dots that hides the route lines; full size from zoom 9.
      'circle-radius': [
        'interpolate', ['linear'], ['zoom'],
        3, ['case', isSelected, 3, 2],
        6, ['case', isSelected, 4.5, 3.5],
        9, ['case', isSelected, 7, 5],
      ],
      'circle-stroke-color': '#ffffff',
      'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 3, 0.75, 6, 1, 9, ['case', isSelected, 2, 1.5]],
    },
  }
}

/**
 * An invisible circle (radius 11 px) on top of every checkpoint dot. The visible
 * dot is only 5-7 px, which is hard to hit with a finger. This layer is only
 * for clicks, the pointer cursor and the tooltip check; it draws nothing.
 * (A circle with opacity 0 is still found by MapLibre's click query.)
 */
const checkpointsHitLayer: LayerProps = {
  id: CHECKPOINTS_HIT_LAYER_ID,
  type: 'circle',
  paint: {
    'circle-radius': 11,
    'circle-opacity': 0,
  },
}

// --- Selection --------------------------------------------------------------

/**
 * Mark the selected route and its checkpoints with feature-state "selected".
 * Feature-state changes the look without sending the data to the map again.
 */
function applySelection(map: MapLibreMap, plan: PlanResponse, selectedRouteId: number | null): void {
  if (!map.getSource(ROUTES_SOURCE_ID) || !map.getSource(CHECKPOINTS_SOURCE_ID)) return
  let checkpointFeatureId = 0 // same numbering as buildCheckpointFeatures
  for (const route of plan.routes) {
    const selected = route.id === selectedRouteId
    map.setFeatureState({ source: ROUTES_SOURCE_ID, id: route.id }, { selected })
    for (let i = 0; i < route.checkpoints.length; i++) {
      map.setFeatureState({ source: CHECKPOINTS_SOURCE_ID, id: checkpointFeatureId }, { selected })
      checkpointFeatureId += 1
    }
  }
}

// --- Component --------------------------------------------------------------

/** What the open popup shows: one checkpoint, or the summary of one route. */
type PopupTarget =
  | { kind: 'checkpoint'; plan: PlanResponse; routeId: number; idx: number }
  | { kind: 'route'; plan: PlanResponse; routeId: number; lon: number; lat: number }

interface MapViewProps {
  plan: PlanResponse | null
  selectedRouteId: number | null
  onSelectRoute: (routeId: number) => void
  /** Called with the MapLibre map when it has loaded (again after "Reload map"), so the slider can use setFeatureState. */
  onMapLoad: (map: MapLibreMap) => void
}

function MapView({ plan, selectedRouteId, onSelectRoute, onMapLoad }: MapViewProps) {
  // The map instance, set in onLoad. Effects below wait for it.
  const [map, setMap] = useState<MapLibreMap | null>(null)
  // The same map, but set as soon as it is created (before it has loaded).
  // Only used to hear about lost graphics, which can also happen while loading.
  const [createdMap, setCreatedMap] = useState<MapLibreMap | null>(null)
  const [cursor, setCursor] = useState('')
  const [popup, setPopup] = useState<PopupTarget | null>(null)
  // The card shown when the map cannot draw, or null when all is well.
  const [problem, setProblem] = useState<MapProblemKind | null>(null)
  // Goes up by one on "Reload map". A new key makes React create a new <Map>.
  const [mapKey, setMapKey] = useState(0)
  // The plan and selected route at the moment the graphics were lost (see below).
  const lostWithRef = useRef<{ plan: PlanResponse | null; selectedRouteId: number | null } | null>(null)

  // GeoJSON is built once per plan, not on every render.
  const routeData = useMemo(() => buildRouteFeatures(plan), [plan])
  const routeLabelData = useMemo(() => buildRouteLabelFeatures(plan), [plan])
  const checkpointData = useMemo(() => buildCheckpointFeatures(plan), [plan])
  const endpointData = useMemo(() => buildEndpointFeatures(plan), [plan])
  const cellData = useMemo(() => buildCellFeatures(plan ? plan.heatmap : null), [plan])

  const handleLoad = useCallback(
    (event: { target: MapLibreMap }) => {
      setMap(event.target)
      onMapLoad(event.target)
    },
    [onMapLoad],
  )

  // react-map-gl gives us the map through `ref` as soon as it is created, and
  // null when the <Map> is removed.
  const handleMapRef = useCallback((ref: MapRef | null) => {
    setCreatedMap(ref ? ref.getMap() : null)
  }, [])

  // Create a new map. The plan, the selected route and the slider stay; the
  // effects below draw them again on the new map when its onLoad comes.
  // Until then App (and so the slider and the route cards) still holds the old,
  // removed map. That is on purpose: it keeps the slider and its hour mounted,
  // and every call on a removed map does nothing. The new map takes over in onMapLoad.
  const reloadMap = useCallback(() => {
    setMap(null) // stop using the old map; its <Map> is removed
    setProblem(null)
    setMapKey((key) => key + 1)
  }, [])

  // The map could not start, or reported an error while running.
  // When the MapLibre constructor fails (no WebGL 2), react-map-gl calls onError
  // with target null (the map does not exist). Other errors (for example a tile
  // that did not load) have the map as target: we only log them, as react-map-gl
  // does when there is no onError.
  const handleError = useCallback((event: ErrorEvent) => {
    if (!event.target) {
      setProblem('no-webgl')
    } else {
      console.error(event.error)
    }
  }, [])

  // The browser can take the map's graphics (WebGL context) away, for example
  // after sleep or with a software graphics driver. MapLibre then stops drawing.
  // - Lost: show the card.
  // - Restored by the browser: MapLibre rebuilds its style from a copy it saved
  //   at the loss and draws again. Feature-state is not in that copy, but the
  //   'sourcedata' listeners (selection here, heatmap in useHeatmapHour) put it
  //   back when the rebuilt sources load. If the plan or the selected route
  //   changed while the map was lost, the copy is old, so we create a new map.
  //   We also create a new map if it was lost before it finished loading: the
  //   saved copy is then empty and MapLibre would stay blank.
  // We listen on `createdMap`, not `map`, so a loss during loading is caught too.
  useEffect(() => {
    if (!createdMap) return
    const onLost = () => {
      lostWithRef.current = { plan, selectedRouteId }
      setProblem('lost')
    }
    const onRestored = () => {
      const lostWith = lostWithRef.current
      lostWithRef.current = null
      const neverLoaded = map === null
      const changed = lostWith && (lostWith.plan !== plan || lostWith.selectedRouteId !== selectedRouteId)
      if (neverLoaded || changed) {
        reloadMap()
      } else {
        setProblem(null)
      }
    }
    createdMap.on('webglcontextlost', onLost)
    createdMap.on('webglcontextrestored', onRestored)
    return () => {
      createdMap.off('webglcontextlost', onLost)
      createdMap.off('webglcontextrestored', onRestored)
    }
  }, [createdMap, map, plan, selectedRouteId, reloadMap])

  const checkpointLayer = useMemo(() => checkpointsLayer(selectedRouteId), [selectedRouteId])

  // A new plan, or a new map after "Reload map": zoom to all routes.
  useEffect(() => {
    if (map && plan) {
      fitToRoutes(map, plan.routes)
    }
  }, [map, plan])

  // Selection: apply it now, and again whenever the route or checkpoint data is
  // (re)loaded by the map, because new data starts without feature-state.
  useEffect(() => {
    if (!map || !plan) return
    const apply = () => applySelection(map, plan, selectedRouteId)
    const onSourceData = (event: MapSourceDataEvent) => {
      const ours = event.sourceId === ROUTES_SOURCE_ID || event.sourceId === CHECKPOINTS_SOURCE_ID
      if (ours && event.sourceDataType === 'metadata') apply()
    }
    apply()
    map.on('sourcedata', onSourceData)
    return () => {
      map.off('sourcedata', onSourceData)
    }
  }, [map, plan, selectedRouteId])

  const handleClick = useCallback(
    (event: MapLayerMouseEvent) => {
      // Features come top-most first. The checkpoint hit layer is above the route
      // lines, so a click on (or near) a dot wins over the line under it.
      const feature = event.features?.[0]
      if (!feature || !plan) {
        setPopup(null)
        return
      }
      const props = feature.properties
      if (feature.layer.id === CHECKPOINTS_HIT_LAYER_ID) {
        setPopup({ kind: 'checkpoint', plan, routeId: Number(props.routeId), idx: Number(props.idx) })
        onSelectRoute(Number(props.routeId))
      } else {
        // A route line or its label: select the route and show its summary where it was clicked.
        const routeId = Number(props.id)
        setPopup({ kind: 'route', plan, routeId, lon: event.lngLat.lng, lat: event.lngLat.lat })
        onSelectRoute(routeId)
      }
    },
    [plan, onSelectRoute],
  )

  // Find what the popup shows in the plan (only if the popup is for this plan).
  let popupRoute: Route | undefined
  let popupCheckpoint: Checkpoint | undefined
  let popupPlace: { lon: number; lat: number } | undefined
  if (popup && popup.plan === plan) {
    popupRoute = plan.routes.find((route) => route.id === popup.routeId)
    if (popup.kind === 'checkpoint') {
      popupCheckpoint = popupRoute?.checkpoints[popup.idx]
      popupPlace = popupCheckpoint
    } else {
      popupPlace = { lon: popup.lon, lat: popup.lat }
    }
  }

  return (
    <>
      <Map
        key={mapKey}
        ref={handleMapRef}
        initialViewState={INITIAL_VIEW}
        mapStyle={MAP_STYLE}
        style={{ width: '100%', height: '100%' }}
        attributionControl={{ customAttribution: WEATHER_ATTRIBUTION }}
        interactiveLayerIds={INTERACTIVE_LAYER_IDS}
        cursor={cursor}
        onMouseEnter={() => setCursor('pointer')}
        onMouseLeave={() => setCursor('')}
        onClick={handleClick}
        onLoad={handleLoad}
        onError={handleError}
        dragRotate={false}
        pitchWithRotate={false}
      >
        <NavigationControl position="top-right" showCompass={false} />

        {/* Order matters: each source's layers are added on top of the ones before. */}
        <Source id={ROUTES_SOURCE_ID} type="geojson" data={routeData}>
          <Layer {...routeCasingLayer} />
          <Layer {...routeOtherLayer} />
          <Layer {...routeRecommendedLayer} />
        </Source>
        <Source id={CHECKPOINTS_SOURCE_ID} type="geojson" data={checkpointData}>
          <Layer {...checkpointLayer} />
          {/* Directly above the visible dots, below the end points. */}
          <Layer {...checkpointsHitLayer} />
        </Source>
        <Source id={ENDPOINTS_SOURCE_ID} type="geojson" data={endpointData}>
          <Layer {...endpointsLayer} />
        </Source>
        <Source id={ROUTE_LABELS_SOURCE_ID} type="geojson" data={routeLabelData}>
          <Layer {...routeLabelsLayer} />
        </Source>
        {/* Added last, but beforeId puts it under the route casing. */}
        <Source id={WX_SOURCE_ID} type="geojson" data={cellData}>
          <Layer {...wxFillLayer} />
        </Source>

        {popupRoute && popupPlace && (
          <Popup
            longitude={popupPlace.lon}
            latitude={popupPlace.lat}
            anchor="bottom"
            offset={12}
            maxWidth="290px"
            closeOnClick={false}
            onClose={() => setPopup(null)}
          >
            {popupCheckpoint ? (
              <CheckpointPopup route={popupRoute} checkpoint={popupCheckpoint} />
            ) : (
              <RoutePopup route={popupRoute} />
            )}
          </Popup>
        )}
      </Map>
      {problem && <MapProblem kind={problem} onReload={reloadMap} />}
    </>
  )
}

export default memo(MapView)
