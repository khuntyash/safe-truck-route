// Turn ISO UTC times from the API into short labels in the user's local time.
// The formatters are created once (creating Intl objects is slow) and reused,
// because the slider label is formatted on every slider move.

const dayTimeFormat = new Intl.DateTimeFormat('en-US', {
  weekday: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

const fullFormat = new Intl.DateTimeFormat('en-US', {
  weekday: 'short',
  day: 'numeric',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
  timeZoneName: 'short',
})

const HOUR_MS = 60 * 60 * 1000

/** Read the parts of a formatted date into a simple lookup object. */
function partsOf(format: Intl.DateTimeFormat, date: Date): Record<string, string> {
  const result: Record<string, string> = {}
  for (const part of format.formatToParts(date)) {
    result[part.type] = part.value
  }
  return result
}

/** A date -> "Tue 14:00" (local time). */
function formatDayTimeDate(date: Date): string {
  const p = partsOf(dayTimeFormat, date)
  return `${p.weekday} ${p.hour}:${p.minute}`
}

/** "2026-12-01T20:00:00Z" -> "Tue 1 Dec, 14:00 CST" (local time + time zone). */
export function formatDateTime(iso: string): string {
  const p = partsOf(fullFormat, new Date(iso))
  return `${p.weekday} ${p.day} ${p.month}, ${p.hour}:${p.minute} ${p.timeZoneName}`
}

/** 47400 -> "13 h 10 min". Short trips: 2700 -> "45 min". */
export function formatDuration(seconds: number): string {
  const totalMinutes = Math.round(seconds / 60)
  const hours = Math.floor(totalMinutes / 60)
  const minutes = totalMinutes % 60
  if (hours === 0) {
    return `${minutes} min`
  }
  return `${hours} h ${minutes} min`
}

/**
 * Slider label: hour 5 after a start of Tue 09:00 -> "Tue 14:00 (now +5 h)".
 * startName says what hour 0 is: "now", or "departure" when the heatmap
 * window starts at a departure that is more than 48 h away.
 */
export function formatSliderLabel(startIso: string, hour: number, startName: 'now' | 'departure' = 'now'): string {
  const date = new Date(Date.parse(startIso) + hour * HOUR_MS)
  const offset = hour === 0 ? startName : `${startName} +${hour} h`
  return `${formatDayTimeDate(date)} (${offset})`
}

// --- Departure input (<input type="datetime-local">) ------------------------
// That input works with local time text like "2026-12-01T14:00" (no time zone).

const MINUTE_MS = 60 * 1000
const DAY_MS = 24 * HOUR_MS

/** How far ahead a departure may be: the weather forecast covers about 7 days. */
export const MAX_DEPARTURE_AHEAD_MS = 7 * DAY_MS

/**
 * How far in the past a departure may be. The server accepts up to 1 hour ago
 * (it then plans "Departing now"); we allow 55 min to leave room for a small
 * difference between the user's clock and the server's clock.
 */
export const MAX_DEPARTURE_PAST_MS = 55 * MINUTE_MS

function twoDigits(value: number): string {
  return String(value).padStart(2, '0')
}

/** Local date -> "2026-12-01T14:00" for a datetime-local input. */
export function toDateTimeLocalValue(date: Date): string {
  const day = `${date.getFullYear()}-${twoDigits(date.getMonth() + 1)}-${twoDigits(date.getDate())}`
  return `${day}T${twoDigits(date.getHours())}:${twoDigits(date.getMinutes())}`
}

/** The start of the current local hour (14:37 -> 14:00). */
function startOfHour(now: Date): Date {
  const date = new Date(now)
  date.setMinutes(0, 0, 0)
  return date
}

/** The next full local hour (14:37 -> 15:00). */
export function nextFullHour(now: Date): Date {
  return new Date(startOfHour(now).getTime() + HOUR_MS)
}

/** The current minute, seconds dropped (14:37:52 -> 14:37). */
export function startOfMinute(now: Date): Date {
  return new Date(Math.floor(now.getTime() / MINUTE_MS) * MINUTE_MS)
}

/** The user's time zone name, e.g. "America/Chicago". */
export const LOCAL_TIME_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone
