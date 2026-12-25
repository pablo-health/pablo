// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Link from "next/link"
import { useRouter } from "next/navigation"
import { useState } from "react"
import { PracticeWeek } from "@/components/practice/PracticeWeek"
import { addDays } from "@/components/portal/appointments/formatting"
import { mondayOf, usePracticeCalendar, weekDays } from "@/hooks/usePracticeCalendar"
import { useUserTimeZone } from "@/hooks/usePreferences"
import { ApiError } from "@/lib/api/client"
import { startSessionFromAppointment } from "@/lib/api/outsideSessions"
import { formatCivilDate, todayCivilDate } from "@/lib/dates"

/** The session a covered visit already has, or a new one; either way, its note. */
async function sessionFor(appointmentId: string): Promise<string> {
  try {
    return (await startSessionFromAppointment(appointmentId)).id
  } catch (error) {
    const started = error instanceof ApiError ? error.details?.session_id : undefined
    if (typeof started === "string") return started
    throw error
  }
}

/** Every clinician's week as the caller may see it, read-only but for a covered visit. */
export default function PracticeCalendarPage() {
  const router = useRouter()
  const timeZone = useUserTimeZone()
  const [weekOffset, setWeekOffset] = useState(0)
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set())
  const monday = addDays(mondayOf(todayCivilDate(timeZone)), 7 * weekOffset)
  const calendar = usePracticeCalendar(monday, timeZone)
  const [openError, setOpenError] = useState(false)

  if (calendar.error instanceof ApiError && calendar.error.status === 403) {
    return (
      <div className="space-y-4">
        <h1 className="text-3xl font-display font-semibold text-neutral-900">Practice calendar</h1>
        <p className="text-neutral-700">
          {calendar.error.code === "CALENDAR_OFF"
            ? "Colleagues' calendars are turned off for you. The practice owner or an admin can change that in Settings."
            : "The practice calendar is for the practice's clinicians."}
        </p>
        <Link href="/dashboard" className="text-primary-700 underline">
          Back to your desk
        </Link>
      </div>
    )
  }

  const clinicians = calendar.data?.clinicians ?? []
  const openVisit = (appointmentId: string) => {
    setOpenError(false)
    sessionFor(appointmentId).then(
      (sessionId) => router.push(`/dashboard/sessions/${sessionId}`),
      () => setOpenError(true),
    )
  }
  const names = new Map(clinicians.map((c) => [c.clinician_id, c.name || "Unnamed clinician"]))
  const toggle = (id: string) =>
    setHidden((prev) => {
      const next = new Set(prev)
      if (!next.delete(id)) next.add(id)
      return next
    })
  const blocks = (calendar.data?.blocks ?? []).filter(
    (b) => b.clinician_ids.length === 0 || b.clinician_ids.some((id) => !hidden.has(id)),
  )

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-display font-semibold text-neutral-900">Practice calendar</h1>
        <p className="text-sm text-neutral-600 mt-1">
          Week of {formatCivilDate(monday, { month: "long", day: "numeric", year: "numeric" })}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="btn-secondary" onClick={() => setWeekOffset((w) => w - 1)}>
          Previous
        </button>
        <button type="button" className="btn-secondary" onClick={() => setWeekOffset(0)}>
          This week
        </button>
        <button type="button" className="btn-secondary" onClick={() => setWeekOffset((w) => w + 1)}>
          Next
        </button>
      </div>
      {clinicians.length > 0 && (
        <fieldset className="flex flex-wrap gap-4">
          <legend className="text-sm font-medium text-neutral-700 mb-1">Clinicians</legend>
          {clinicians.map((c) => (
            <label key={c.clinician_id} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={!hidden.has(c.clinician_id)}
                onChange={() => toggle(c.clinician_id)}
              />
              {names.get(c.clinician_id)}
            </label>
          ))}
        </fieldset>
      )}
      {calendar.isPending ? (
        <p className="text-sm text-neutral-600">Loading…</p>
      ) : calendar.isError ? (
        <p className="text-sm text-neutral-700">The practice calendar didn&apos;t load. Try again in a moment.</p>
      ) : calendar.data.blocks.length === 0 ? (
        <p className="text-sm text-neutral-600">Nothing scheduled this week.</p>
      ) : (
        <PracticeWeek
          days={weekDays(monday)}
          blocks={blocks}
          clinicianNames={names}
          timeZone={timeZone}
          onOpenVisit={openVisit}
        />
      )}
      {openError && (
        <p role="alert" className="text-sm text-neutral-700">
          That visit didn&apos;t open. Try again in a moment.
        </p>
      )}
    </div>
  )
}
