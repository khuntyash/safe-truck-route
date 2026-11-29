// A card in the middle of the map area, shown when the map cannot draw.
//
// Two problems (MapView decides which one):
// - 'lost':     the browser reset the map's graphics (the WebGL context was lost,
//               for example after sleep or on a PC without a graphics driver).
// - 'no-webgl': the map could not start at all, because the browser has no WebGL 2.
//
// The button asks MapView to create the map again. The rest of the page (form,
// route cards, slider) keeps working while this card is shown.
//
// Accessibility: the card is role="alert", so a screen reader reads it at once,
// and the button gets the keyboard focus when the card appears (and gives it
// back when the card goes away).
import { useEffect, useRef } from 'react'

export type MapProblemKind = 'lost' | 'no-webgl'

const TEXTS: Record<MapProblemKind, { title: string; message: string; button: string }> = {
  lost: {
    title: 'The map stopped drawing',
    message:
      "Your browser reset the map's graphics (this can happen after sleep or on PCs without a graphics driver).",
    button: 'Reload map',
  },
  'no-webgl': {
    title: 'Your browser cannot draw the map',
    message:
      'The map needs WebGL 2. Turn on graphics acceleration in your browser settings ' +
      '(Chrome: Settings > System > Use graphics acceleration when available), then reload the page.',
    button: 'Try again',
  },
}

interface MapProblemProps {
  kind: MapProblemKind
  /** Creates the map again (only the map, not the page). */
  onReload: () => void
}

export default function MapProblem({ kind, onReload }: MapProblemProps) {
  const buttonRef = useRef<HTMLButtonElement>(null)
  const text = TEXTS[kind]

  // Move the keyboard focus to the button when the card appears (or changes kind).
  // When the card goes away, give the focus back to where it was, so a keyboard
  // user does not land at the top of the page. (Not if they already moved it.)
  useEffect(() => {
    const previous = document.activeElement
    const button = buttonRef.current
    button?.focus()
    return () => {
      const focusIsLost = document.activeElement === button || document.activeElement === document.body
      if (focusIsLost && previous instanceof HTMLElement && previous.isConnected) previous.focus()
    }
  }, [kind])

  return (
    <div className="map-card map-problem" role="alert">
      <h2 className="map-problem__title">{text.title}</h2>
      <p className="map-problem__message">{text.message}</p>
      <button ref={buttonRef} type="button" className="button button--primary" onClick={onReload}>
        {text.button}
      </button>
    </div>
  )
}
