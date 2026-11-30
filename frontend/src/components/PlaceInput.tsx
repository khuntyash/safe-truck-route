// A place search box: the user types, we search after a short pause, and the
// user picks a result from the list.
//
// - Search starts 400 ms after the last key press, and only for 3+ characters.
// - When the user keeps typing, the previous search request is cancelled.
// - Keyboard: ArrowDown / ArrowUp move in the list, Enter picks, Escape closes.
// - Accessibility: the ARIA "combobox" pattern. The input stays focused and
//   aria-activedescendant tells screen readers which option is highlighted.
// - The value is {text, place}. place is set only by picking from the list,
//   and editing the text after a pick clears it.
import { useEffect, useId, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { getGeocode, toApiError } from '../api'
import type { Place } from '../types'

const DEBOUNCE_MS = 400
const MIN_QUERY_LENGTH = 3

export interface PlaceValue {
  /** What is in the text box. */
  text: string
  /** The picked place, or null if the user has not picked one from the list. */
  place: Place | null
}

type SearchStatus = 'idle' | 'loading' | 'results' | 'empty' | 'error'

interface PlaceInputProps {
  id: string
  label: string
  placeholder: string
  value: PlaceValue
  onChange: (value: PlaceValue) => void
  /** A validation message to show under the box (from the form or the server). */
  error?: string
}

export default function PlaceInput({ id, label, placeholder, value, onChange, error }: PlaceInputProps) {
  const listId = useId()
  const hintId = useId()
  const errorId = useId()

  const [results, setResults] = useState<Place[]>([])
  const [status, setStatus] = useState<SearchStatus>('idle')
  const [searchedText, setSearchedText] = useState('') // for "No place found for '...'"
  const [searchError, setSearchError] = useState('')
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)

  const inputRef = useRef<HTMLInputElement>(null)
  const timerRef = useRef<number | null>(null) // the pending (debounced) search
  const requestRef = useRef<AbortController | null>(null) // the search request in flight

  /** Stop the pending search and cancel the request in flight, if any. */
  function cancelSearch() {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
    requestRef.current?.abort()
    requestRef.current = null
  }

  // Leaving the page: do not leave timers or requests behind.
  useEffect(() => cancelSearch, [])

  async function search(query: string) {
    const controller = new AbortController()
    requestRef.current = controller
    setStatus('loading')
    try {
      const places = await getGeocode(query, controller.signal)
      setResults(places)
      setSearchedText(query)
      setStatus(places.length > 0 ? 'results' : 'empty')
      setActiveIndex(places.length > 0 ? 0 : -1) // Enter picks the top result
      // Open the list only if the user is still in this box.
      setOpen(document.activeElement === inputRef.current)
    } catch (caught) {
      if (controller.signal.aborted) return // a newer search replaced this one
      const apiError = toApiError(caught)
      setResults([])
      setStatus('error')
      setSearchError(
        apiError.code === 'RATE_LIMITED' && apiError.retryAfterS !== null
          ? `Too many searches. Try again in ${apiError.retryAfterS} s.`
          : `Place search failed: ${apiError.message}`,
      )
    } finally {
      if (requestRef.current === controller) requestRef.current = null
    }
  }

  function handleTextChange(text: string) {
    onChange({ text, place: null }) // editing the text clears an earlier pick
    cancelSearch()
    if (text.trim().length < MIN_QUERY_LENGTH) {
      setResults([])
      setStatus('idle')
      setOpen(false)
      return
    }
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null
      void search(text.trim())
    }, DEBOUNCE_MS)
  }

  function pick(place: Place) {
    cancelSearch()
    onChange({ text: place.label, place })
    setResults([])
    setStatus('idle')
    setOpen(false)
    setActiveIndex(-1)
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    const hasResults = status === 'results' && results.length > 0
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!hasResults) return
      event.preventDefault() // do not move the text cursor
      if (!open) {
        setOpen(true)
        return
      }
      const step = event.key === 'ArrowDown' ? 1 : -1
      // Wrap around at both ends.
      setActiveIndex((index) => (index + step + results.length) % results.length)
    } else if (event.key === 'Enter') {
      if (open && hasResults && activeIndex >= 0) {
        event.preventDefault() // pick the place instead of submitting the form
        pick(results[activeIndex])
      }
    } else if (event.key === 'Escape') {
      if (open) {
        event.preventDefault()
        setOpen(false)
      }
    }
  }

  // The result list floats under the box while it is open.
  const showOptions = open && status === 'results' && results.length > 0
  const activeOptionId = showOptions && activeIndex >= 0 ? `${listId}-option-${activeIndex}` : undefined

  // "No place found" and search errors are shown as a line under the box.
  let hint = ''
  if (status === 'empty') hint = `No place found for '${searchedText}'. Try 'City, ST'.`
  if (status === 'error') hint = searchError
  const describedBy = [hint && hintId, error && errorId].filter(Boolean).join(' ') || undefined

  return (
    <div className="field">
      <label className="field__label" htmlFor={id}>
        {label}
      </label>
      <div className="place-input">
        <input
          ref={inputRef}
          id={id}
          className={error ? 'input input--invalid' : 'input'}
          type="text"
          role="combobox"
          autoComplete="off"
          spellCheck={false}
          placeholder={placeholder}
          value={value.text}
          onChange={(event) => handleTextChange(event.target.value)}
          onKeyDown={handleKeyDown}
          onFocus={() => {
            if (!value.place && results.length > 0) setOpen(true)
          }}
          onBlur={() => setOpen(false)}
          aria-expanded={showOptions}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={activeOptionId}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy}
        />
        {status === 'loading' && <span className="str-spinner str-spinner--input" aria-label="Searching" role="img" />}
        {value.place && (
          <svg className="place-input__check" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
        )}

        {/* The listbox is always in the page, so aria-controls always points to something. */}
        <ul id={listId} role="listbox" aria-label={`${label} suggestions`} className="place-list" hidden={!showOptions}>
          {showOptions &&
            results.map((place, index) => (
              <li
                key={`${place.label}-${place.lat}-${place.lon}`}
                id={`${listId}-option-${index}`}
                role="option"
                aria-selected={index === activeIndex}
                className={index === activeIndex ? 'place-list__option place-list__option--active' : 'place-list__option'}
                // mousedown would blur the input and close the list before the click.
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => pick(place)}
                onMouseEnter={() => setActiveIndex(index)}
              >
                <svg className="place-list__pin" viewBox="0 0 16 16" aria-hidden="true">
                  <path d="M8 1.5a4.5 4.5 0 0 0-4.5 4.5c0 3.4 4.5 8.5 4.5 8.5s4.5-5.1 4.5-8.5A4.5 4.5 0 0 0 8 1.5zm0 6.3a1.8 1.8 0 1 1 0-3.6 1.8 1.8 0 0 1 0 3.6z" />
                </svg>
                {place.label}
              </li>
            ))}
        </ul>
      </div>
      {/* Always in the page, so screen readers announce the hint when it appears. */}
      <p id={hintId} className="field__hint field__hint--search" role="status">
        {hint}
      </p>
      {error && (
        <p id={errorId} className="field__error">
          {error}
        </p>
      )}
    </div>
  )
}
