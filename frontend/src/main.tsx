import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { setWorkerUrl } from 'maplibre-gl'
// `?worker&url` makes Vite bundle the MapLibre worker as its own file and give us its URL.
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'
import 'maplibre-gl/dist/maplibre-gl.css'
import './index.css'
import App from './App.tsx'

// MapLibre v6 runs its tile work in a module web worker. By default it looks for
// the worker file next to its own file, which does not exist after Vite bundles
// the code, so we tell it where Vite put the worker. This must run before any map is created.
setWorkerUrl(workerUrl)

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
