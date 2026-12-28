// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Week A or Week B of a two-week pattern, the same arithmetic as the
 * engine's `week_letter`: whole calendar weeks from the Monday of the
 * anchor's week, so no clock or daylight-saving change can move it.
 */

export type WeekLetter = "a" | "b"

const MS_PER_DAY = 86_400_000

/** A "YYYY-MM-DD" date as days since 1970-01-01, read as a calendar date. */
function dayNumber(civil: string): number {
  const [y, m, d] = civil.slice(0, 10).split("-").map(Number)
  return Date.UTC(y, m - 1, d) / MS_PER_DAY
}

/** The Monday of the week `civil` falls in, as "YYYY-MM-DD". */
export function mondayOf(civil: string): string {
  const day = dayNumber(civil)
  // 1970-01-01 was a Thursday, so day 0 is weekday 3 counting from Monday.
  const monday = day - ((day + 3) % 7)
  return new Date(monday * MS_PER_DAY).toISOString().slice(0, 10)
}

export function weekLetter(civil: string, weekAStart: string): WeekLetter {
  const weeks = (dayNumber(mondayOf(civil)) - dayNumber(mondayOf(weekAStart))) / 7
  return Math.abs(weeks) % 2 === 1 ? "b" : "a"
}
