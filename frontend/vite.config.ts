import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig(({ command }) => ({
  plugins: [react()],
  // In production Django (WhiteNoise) serves the built files under /static/.
  base: command === 'build' ? '/static/' : '/',
  // MapLibre v6 starts its worker with `new Worker(url, { type: 'module' })`,
  // so the worker bundle must be an ES module (Vite's default is 'iife').
  worker: {
    format: 'es',
  },
  build: {
    // MapLibre GL alone is about 1.1 MB minified (about 300 kB gzipped), and the
    // map is the main part of this app, so the default 500 kB warning does not fit.
    chunkSizeWarningLimit: 1200,
    rolldownOptions: {
      output: {
        // Put MapLibre in its own file. It changes less often than our code,
        // so the browser can keep it cached between deploys.
        codeSplitting: {
          groups: [{ name: 'maplibre', test: /node_modules[/\\]maplibre-gl[/\\]/ }],
        },
      },
    },
  },
  server: {
    // In development, Vite forwards API calls to the local Django server.
    proxy: {
      '/api': 'http://127.0.0.1:8000',
    },
  },
}))
