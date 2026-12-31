// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The zone the browser runs in, and the one a spec must format expected
 * dates in.
 *
 * The stack runs in UTC and so does the Node process running the specs, so a
 * spec that formats "today" with a bare `toLocaleDateString()` gets UTC's
 * date. The page shows the browser's date. For four hours every evening
 * those are different days. Format with this zone instead.
 */
export const BROWSER_TIME_ZONE = "America/New_York"

const DAY_MS = 24 * 60 * 60 * 1000

/**
 * *hour* o'clock (0-23) on the most recent Friday in the browser's zone that
 * is already behind us, and that Friday's date as "YYYY-MM-DD". In the past
 * rather than ahead, so the sign-in token the stack issued a moment ago still
 * reads as current under a browser clock installed at it.
 *
 * The UTC guess assumes standard time (UTC-5); the zone's own answer for the
 * guess corrects it in daylight time.
 */
export function lastFridayAt(hour: number): { at: Date; civil: string } {
  const now = Date.now()
  const inZone = (at: Date, options: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat("en-US", { timeZone: BROWSER_TIME_ZONE, ...options }).format(at)
  for (let back = 0; back < 8; back++) {
    const day = new Date(now - back * DAY_MS)
    if (inZone(day, { weekday: "long" }) !== "Friday") continue
    const civil = new Intl.DateTimeFormat("en-CA", { timeZone: BROWSER_TIME_ZONE }).format(day)
    const [y, m, d] = civil.split("-").map(Number)
    const guess = new Date(Date.UTC(y, m - 1, d, hour + 5))
    const drawn = Number(inZone(guess, { hour: "numeric", hourCycle: "h23" }))
    const at = new Date(guess.getTime() + (hour - drawn) * 60 * 60 * 1000)
    if (at.getTime() < now) return { at, civil }
  }
  throw new Error(`no Friday at ${hour}:00 in the last week`)
}
