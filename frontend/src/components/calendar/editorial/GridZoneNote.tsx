// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { browserTimeZone } from "@/lib/dates"
import { useNow } from "@/hooks/useNow"

/** "Eastern Time", "Coordinated Universal Time": a zone as a reader names it. */
export function zoneName(timeZone: string, at: Date = new Date()): string {
  const named = (style: "longGeneric" | "long") =>
    new Intl.DateTimeFormat("en-US", { timeZone, timeZoneName: style })
      .formatToParts(at)
      .find((p) => p.type === "timeZoneName")?.value
  // The generic name ("Eastern Time") reads best; a zone without one comes
  // back as an offset ("GMT+00:00"), and its long name is the better word.
  const generic = named("longGeneric")
  return (generic && !generic.startsWith("GMT") ? generic : named("long")) ?? timeZone
}

/** Whether two zones show the same clock at `at` (the calendar passes the first day on screen). */
function sameClock(a: string, b: string, at: Date): boolean {
  const clock = (timeZone: string) =>
    at.toLocaleString("en-US", { timeZone, hourCycle: "h23" })
  return clock(a) === clock(b)
}

/**
 * Says which zone the grid is drawn in, when that is not the clinician's own.
 *
 * The calendar draws everything in the device's zone: the hour labels, the
 * appointment cards and the working hours, which are kept in the clinician's
 * time zone setting and converted onto the grid (see `schedule.ts`). That
 * keeps every time on screen where it falls for the person looking. When the
 * device and the setting disagree (travel, a laptop set to another zone), the
 * working hours land at unfamiliar clock times, so the calendar names its
 * zone instead of leaving the reader to wonder. Nothing shows when they agree.
 */
export function GridZoneNote({ timeZone, now: fixedNow }: { timeZone?: string; now?: Date }) {
  const tick = useNow()
  const now = fixedNow ?? tick
  const device = browserTimeZone()
  if (!timeZone || sameClock(timeZone, device, now)) return null
  return (
    <p
      data-testid="calendar-zone-note"
      className="text-xs"
      style={{ color: "var(--ed-ink-muted)" }}
    >
      Times are in {zoneName(device, now)}, this device&apos;s time zone. Your hours are set in{" "}
      {zoneName(timeZone, now)}.
    </p>
  )
}
