// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * RemovedAppointmentsSection
 *
 * Upcoming appointments booked with clinicians who have left the practice.
 * Removal leaves them on the calendar; here the owner or an admin gives each
 * one to a colleague who sees the client, at the same time or a new one, or
 * cancels it. Shown only when there is something to rearrange.
 */

"use client"

import { useState } from "react"
import { CalendarClock, Loader2 } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import {
  useRearrangeRemovedAppointment,
  useRemovedAppointments,
  type RemovedAppointmentAction,
} from "@/hooks/usePracticeMembers"
import { ApiError } from "@/lib/api/client"
import type { RemovedAppointment } from "@/lib/api/practiceMembers"
import { formatDate, formatTime } from "@/lib/dates"
import { ListRow } from "./ui"

const SELECT = "h-9 rounded-md border border-neutral-300 px-2 text-sm"

type Mode = "reassign" | "reschedule" | "cancel"

function rearrangeErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 404) {
    return "Someone already changed this appointment."
  }
  if (error instanceof ApiError && (error.status === 409 || error.status === 422)) {
    return error.message
  }
  return "That didn't go through. Try again."
}

/** "2026-12-30T15:00" in the browser's zone, for a datetime-local input. */
function localInputValue(iso: string): string {
  const at = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, "0")
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}T${pad(at.getHours())}:${pad(at.getMinutes())}`
}

function AppointmentRow({
  appointment,
  names,
}: {
  appointment: RemovedAppointment
  names: Map<string, string>
}) {
  const people = usePeopleTerm()
  const rearrange = useRearrangeRemovedAppointment()
  const [mode, setMode] = useState<Mode | null>(null)
  const [clinicianId, setClinicianId] = useState(
    appointment.primary_clinician_id ?? appointment.clinician_options[0] ?? "",
  )
  const [startAt, setStartAt] = useState(localInputValue(appointment.start_at))

  const client = appointment.client_name ?? `No clinician sees this ${people.one}`
  const when = `${formatDate(appointment.start_at)}, ${formatTime(appointment.start_at)}`
  const what = [when, `with ${appointment.clinician_name}`, appointment.appointment_type]
    .filter(Boolean)
    .join(" · ")

  const act = (action: RemovedAppointmentAction) =>
    rearrange.mutate(action, { onSuccess: () => setMode(null) })

  const picker = (
    <select
      aria-label={`Who takes ${client} on ${when}`}
      value={clinicianId}
      onChange={(e) => setClinicianId(e.target.value)}
      className={SELECT}
    >
      {appointment.clinician_options.map((id) => (
        <option key={id} value={id}>
          {names.get(id) ?? id}
        </option>
      ))}
    </select>
  )

  return (
    <ListRow
      icon={CalendarClock}
      title={client}
      subtitle={
        <>
          {what}
          {rearrange.isError && (
            <span role="alert" className="mt-1 block text-sm text-destructive">
              {rearrangeErrorMessage(rearrange.error)}
            </span>
          )}
        </>
      }
    >
      {mode === null && (
        <>
          {appointment.clinician_options.length > 0 && (
            <>
              <Button variant="ghost" size="sm" onClick={() => setMode("reassign")}>
                Reassign
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setMode("reschedule")}>
                Reschedule
              </Button>
            </>
          )}
          <Button variant="ghost" size="sm" onClick={() => setMode("cancel")}>
            Cancel
          </Button>
        </>
      )}
      {mode === "reassign" && (
        <>
          {picker}
          <Button
            size="sm"
            disabled={!clinicianId || rearrange.isPending}
            onClick={() => act({ kind: "reassign", id: appointment.id, clinicianId })}
          >
            Reassign
          </Button>
        </>
      )}
      {mode === "reschedule" && (
        <>
          {picker}
          <Input
            type="datetime-local"
            aria-label={`New time for ${client}`}
            value={startAt}
            onChange={(e) => setStartAt(e.target.value)}
            className="h-9 w-auto"
          />
          <Button
            size="sm"
            disabled={!clinicianId || !startAt || rearrange.isPending}
            onClick={() =>
              act({
                kind: "reassign",
                id: appointment.id,
                clinicianId,
                startAt: new Date(startAt).toISOString(),
              })
            }
          >
            Save time
          </Button>
        </>
      )}
      {mode === "cancel" && (
        <Button
          size="sm"
          variant="destructive"
          disabled={rearrange.isPending}
          onClick={() => act({ kind: "cancel", id: appointment.id })}
        >
          Cancel appointment
        </Button>
      )}
      {mode !== null && (
        <Button
          variant="ghost"
          size="sm"
          disabled={rearrange.isPending}
          onClick={() => {
            rearrange.reset()
            setMode(null)
          }}
        >
          Back
        </Button>
      )}
      {rearrange.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-label="Saving" />}
    </ListRow>
  )
}

export function RemovedAppointmentsSection() {
  const { data } = useRemovedAppointments()
  if (!data || data.appointments.length === 0) return null
  const names = new Map(data.clinicians.map((c) => [c.user_id, c.name]))

  return (
    <section aria-label="Appointments to rearrange" className="border-t border-border pt-4">
      <h3 className="mb-1 text-[12.5px] font-medium text-muted-foreground">Appointments to rearrange</h3>
      <p className="mb-2 text-[12.5px] text-muted-foreground">
        Booked with clinicians who have left the practice.
      </p>
      <ul>
        {data.appointments.map((appointment) => (
          <AppointmentRow key={appointment.id} appointment={appointment} names={names} />
        ))}
      </ul>
    </section>
  )
}
