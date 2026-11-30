// The trip form: origin, destination, departure time, load and checkpoint interval.
//
// The form checks the values itself before it sends anything (inline messages
// under each field). Server VALIDATION_ERRORs that name a field are shown under
// that field too (App passes them in as serverError).
import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import type { PlanField } from '../api'
import {
  LOCAL_TIME_ZONE,
  MAX_DEPARTURE_AHEAD_MS,
  MAX_DEPARTURE_PAST_MS,
  nextFullHour,
  startOfMinute,
  toDateTimeLocalValue,
} from '../time'
import type { PlanRequest } from '../types'
import PlaceInput from './PlaceInput'
import type { PlaceValue } from './PlaceInput'

const DEFAULT_LOAD_LB = '38000'
const MIN_LOAD_LB = 1
const MAX_LOAD_LB = 80_000
const INTERVALS = [10, 25, 50] as const
type IntervalMiles = (typeof INTERVALS)[number]

const EMPTY_PLACE: PlaceValue = { text: '', place: null }

const DEPARTURE_RANGE_MESSAGE = 'Pick a time between now and 7 days ahead (weather forecast limit).'

// The id of each field's input, in screen order. Used to focus the first wrong field.
const FIELD_INPUT_IDS: Record<PlanField, string> = {
  origin: 'trip-origin',
  destination: 'trip-destination',
  departure_iso: 'trip-departure',
  load_lb: 'trip-load',
  interval_miles: 'trip-interval-25',
}

type FieldErrors = Partial<Record<PlanField, string>>

/** Move keyboard focus to a field's input. For the interval, focus the checked radio. */
function focusField(field: PlanField, intervalMiles: IntervalMiles) {
  const inputId = field === 'interval_miles' ? `trip-interval-${intervalMiles}` : FIELD_INPUT_IDS[field]
  document.getElementById(inputId)?.focus()
}

interface TripFormProps {
  loading: boolean
  onSubmit: (request: PlanRequest) => void
  /** A server VALIDATION_ERROR for one field, shown under that field. id is new for every error. */
  serverError: { id: number; field: PlanField; message: string } | null
  /** Called when the user changes a field, so App can clear the server error. */
  onEdit: () => void
}

/** The allowed departure window, as datetime-local text (used for the input's min and max). */
interface DepartureLimits {
  min: string
  max: string
}

/** The earliest departure we accept, to the minute (about 55 min ago, see MAX_DEPARTURE_PAST_MS). */
function earliestDeparture(now: Date): Date {
  return startOfMinute(new Date(now.getTime() - MAX_DEPARTURE_PAST_MS))
}

function departureLimits(now: Date): DepartureLimits {
  return {
    min: toDateTimeLocalValue(earliestDeparture(now)),
    max: toDateTimeLocalValue(startOfMinute(new Date(now.getTime() + MAX_DEPARTURE_AHEAD_MS))),
  }
}

interface FormValues {
  origin: PlaceValue
  destination: PlaceValue
  departure: string // datetime-local text, e.g. "2026-12-01T14:00"
  load: string // the text in the load box
}

/** Two picks are the same place when the label or the coordinates match. */
function isSamePlace(a: PlaceValue, b: PlaceValue): boolean {
  if (!a.place || !b.place) return false
  const sameLabel = a.place.label.trim().toLowerCase() === b.place.label.trim().toLowerCase()
  const sameSpot = a.place.lat === b.place.lat && a.place.lon === b.place.lon
  return sameLabel || sameSpot
}

function placeError(value: PlaceValue, emptyMessage: string): string | undefined {
  if (value.text.trim() === '') return emptyMessage
  if (!value.place) return 'Pick a place from the list.'
  return undefined
}

/** Check every field. Returns a message for each wrong field (an empty object = all good). */
function validateForm(values: FormValues, now: Date): FieldErrors {
  const errors: FieldErrors = {}

  const originError = placeError(values.origin, 'Enter a starting place.')
  const destinationError = placeError(values.destination, 'Enter a destination.')
  if (originError) errors.origin = originError
  if (destinationError) errors.destination = destinationError
  if (!originError && !destinationError && isSamePlace(values.origin, values.destination)) {
    errors.destination = 'Origin and destination are the same place. Pick two different places.'
  }

  // A time in the last hour is allowed: the server plans it as "Departing now".
  const departureMs = new Date(values.departure).getTime()
  if (values.departure === '' || Number.isNaN(departureMs)) {
    errors.departure_iso = 'Pick a departure date and time.'
  } else if (
    departureMs < earliestDeparture(now).getTime() ||
    departureMs > now.getTime() + MAX_DEPARTURE_AHEAD_MS
  ) {
    errors.departure_iso = DEPARTURE_RANGE_MESSAGE
  }

  const loadLb = Number(values.load)
  if (values.load.trim() === '' || !Number.isInteger(loadLb) || loadLb < MIN_LOAD_LB || loadLb > MAX_LOAD_LB) {
    errors.load_lb = 'Enter a whole number from 1 to 80,000 lb.'
  }
  return errors
}

export default function TripForm({ loading, onSubmit, serverError, onEdit }: TripFormProps) {
  const [origin, setOrigin] = useState<PlaceValue>(EMPTY_PLACE)
  const [destination, setDestination] = useState<PlaceValue>(EMPTY_PLACE)
  const [departure, setDeparture] = useState(() => toDateTimeLocalValue(nextFullHour(new Date())))
  const [limits, setLimits] = useState(() => departureLimits(new Date()))
  const [load, setLoad] = useState(DEFAULT_LOAD_LB)
  const [intervalMiles, setIntervalMiles] = useState<IntervalMiles>(25)
  // Goes up on every swap. Used in the place boxes' keys, so each box starts
  // fresh (its search list and hints belong to the old text).
  const [swapCount, setSwapCount] = useState(0)
  // The time of the last Plan click, or null before the first click. Messages
  // appear after the first click and then update while the user edits.
  // (Render code should not read the clock, so we keep the click time in state.)
  const [checkedAt, setCheckedAt] = useState<number | null>(null)

  const values: FormValues = { origin, destination, departure, load }
  const errors = checkedAt === null ? {} : validateForm(values, new Date(checkedAt))

  /** The message under a field: our own check first, otherwise the server's. */
  function messageFor(field: PlanField): string | undefined {
    if (errors[field]) return errors[field]
    if (serverError && serverError.field === field) return serverError.message
    return undefined
  }

  // A new server error about a field: focus that field, so screen readers read
  // its message (the input points to the message with aria-describedby).
  // It runs again only for a new error (new id), not on every render.
  const serverErrorId = serverError?.id
  const serverErrorField = serverError?.field
  useEffect(() => {
    if (serverErrorField) focusField(serverErrorField, intervalMiles)
  }, [serverErrorId, serverErrorField, intervalMiles])

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const now = new Date()
    setCheckedAt(now.getTime())
    setLimits(departureLimits(now))

    const found = validateForm(values, now)
    const firstWrong = (Object.keys(FIELD_INPUT_IDS) as PlanField[]).find((field) => found[field])
    if (firstWrong) {
      focusField(firstWrong, intervalMiles)
      return
    }
    if (!origin.place || !destination.place) return // already checked above; this line is for TypeScript

    onSubmit({
      origin: origin.place,
      destination: destination.place,
      // datetime-local text is local time; toISOString() turns it into UTC with "Z".
      departure_iso: new Date(departure).toISOString(),
      load_lb: Number(load),
      interval_miles: intervalMiles,
    })
  }

  function swapPlaces() {
    setOrigin(destination)
    setDestination(origin)
    setSwapCount((count) => count + 1)
    onEdit()
  }

  function leaveNow() {
    const now = new Date()
    setLimits(departureLimits(now))
    setDeparture(toDateTimeLocalValue(startOfMinute(now)))
    onEdit()
  }

  const departureMessage = messageFor('departure_iso')
  const loadMessage = messageFor('load_lb')
  const intervalMessage = messageFor('interval_miles')

  return (
    <form className="trip-form" onSubmit={handleSubmit} noValidate aria-label="Plan a trip">
      <div className="trip-form__places">
        <PlaceInput
          key={`origin-${swapCount}`}
          id={FIELD_INPUT_IDS.origin}
          label="From"
          placeholder="City or address, e.g. Dallas, TX"
          value={origin}
          onChange={(value) => {
            setOrigin(value)
            onEdit()
          }}
          error={messageFor('origin')}
        />
        <button
          type="button"
          className="swap-button"
          onClick={swapPlaces}
          aria-label="Swap origin and destination"
          title="Swap origin and destination"
        >
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="M5 2.5v11M5 13.5l-2.5-2.5M5 13.5l2.5-2.5M11 13.5v-11M11 2.5L8.5 5M11 2.5l2.5 2.5" />
          </svg>
        </button>
        <PlaceInput
          key={`destination-${swapCount}`}
          id={FIELD_INPUT_IDS.destination}
          label="To"
          placeholder="City or address, e.g. Denver, CO"
          value={destination}
          onChange={(value) => {
            setDestination(value)
            onEdit()
          }}
          error={messageFor('destination')}
        />
      </div>

      <div className="field">
        <div className="field__label-row">
          <label className="field__label" htmlFor={FIELD_INPUT_IDS.departure_iso}>
            Departure
          </label>
          <button type="button" className="link-button" onClick={leaveNow}>
            Leave now
          </button>
        </div>
        <input
          id={FIELD_INPUT_IDS.departure_iso}
          className={departureMessage ? 'input input--invalid' : 'input'}
          type="datetime-local"
          value={departure}
          min={limits.min}
          max={limits.max}
          onFocus={() => setLimits(departureLimits(new Date()))}
          onChange={(event) => {
            setDeparture(event.target.value)
            onEdit()
          }}
          aria-invalid={departureMessage ? true : undefined}
          aria-describedby={departureMessage ? 'trip-departure-hint trip-departure-error' : 'trip-departure-hint'}
        />
        <p id="trip-departure-hint" className="field__hint">
          Your local time ({LOCAL_TIME_ZONE}), up to 7 days ahead.
        </p>
        {departureMessage && (
          <p id="trip-departure-error" className="field__error">
            {departureMessage}
          </p>
        )}
      </div>

      <div className="trip-form__row">
        <div className="field">
          <label className="field__label" htmlFor={FIELD_INPUT_IDS.load_lb}>
            Load weight
          </label>
          <div className="input-with-unit">
            <input
              id={FIELD_INPUT_IDS.load_lb}
              className={loadMessage ? 'input input--invalid' : 'input'}
              type="number"
              inputMode="numeric"
              min={MIN_LOAD_LB}
              max={MAX_LOAD_LB}
              step={1}
              value={load}
              onChange={(event) => {
                setLoad(event.target.value)
                onEdit()
              }}
              aria-invalid={loadMessage ? true : undefined}
              aria-describedby={loadMessage ? 'trip-load-error' : undefined}
            />
            <span className="input-with-unit__unit" aria-hidden="true">
              lb
            </span>
          </div>
        </div>

        <fieldset className="field segmented-field">
          <legend className="field__label">Check weather every</legend>
          <div className="segmented">
            {INTERVALS.map((miles) => (
              <label key={miles} className="segmented__option">
                <input
                  id={`trip-interval-${miles}`}
                  type="radio"
                  name="interval"
                  value={miles}
                  checked={intervalMiles === miles}
                  aria-invalid={intervalMessage ? true : undefined}
                  aria-describedby={intervalMessage ? 'trip-interval-error' : undefined}
                  onChange={() => {
                    setIntervalMiles(miles)
                    onEdit()
                  }}
                />
                <span>{miles} mi</span>
              </label>
            ))}
          </div>
        </fieldset>
      </div>
      {loadMessage && (
        <p id="trip-load-error" className="field__error">
          {loadMessage}
        </p>
      )}
      {intervalMessage && (
        <p id="trip-interval-error" className="field__error">
          {intervalMessage}
        </p>
      )}

      <button type="submit" className="button button--primary button--block" disabled={loading}>
        {loading && <span className="str-spinner" aria-hidden="true" />}
        {loading ? 'Planning routes…' : 'Plan safest route'}
      </button>
    </form>
  )
}
