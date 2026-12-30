// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A day of openings, with arrows to walk to the next one.
 *
 * Fetches on mount and on every day change, and owns its own loading, empty
 * and error states — the same self-contained pattern the rest of the portal's
 * screens use, so a slot can be dropped into the shell without a parent
 * arranging data for it.
 *
 * **Day navigation is bounded to the booking horizon**, which the
 * server enforces independently. Stopping the arrows at the same edge is a
 * courtesy that keeps a patient from walking into a day that answers "nothing
 * open" for a reason that has nothing to do with the diary; it is not the
 * control, and it must never be more permissive than the server.
 *
 * A 403 mid-browse means the practice turned booking off between one render
 * and the next. That surfaces to the parent rather than being drawn here: the
 * module already knows how to say what a patient can do instead, and two
 * screens answering the same question differently is how copy starts
 * contradicting itself.
 */

"use client"

import { useEffect, useState } from "react"
import { ChevronLeft, ChevronRight, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { getPatientSlots, type PatientSlot } from "@/lib/api/patientAppointments"
import { NO_SLOTS, SLOTS_FAILED } from "./appointmentsCopy"
import { addDays, daysBetween, formatDayHeading, formatTime, practiceDate } from "./formatting"
import { useNow } from "@/hooks/useNow"

type Phase = "loading" | "ready" | "error"

export interface SlotPickerProps {
  token: string
  timeZone: string
  durationMinutes: number
  maxHorizonDays: number
  /** The self-bookable type being browsed, when known; its window then shapes the openings. */
  sessionType?: string
  /** The appointment being moved; the server lists against its own type's window. */
  appointmentId?: string
  /** Defaults to now. Tests inject a fixed instant so the day is not the clock's. */
  now?: Date
  onPick: (slot: PatientSlot) => void
  /** The practice stopped taking bookings while the patient was browsing. */
  onBookingClosed: () => void
}

export function SlotPicker({
  token,
  timeZone,
  durationMinutes,
  maxHorizonDays,
  sessionType,
  appointmentId,
  now,
  onPick,
  onBookingClosed,
}: SlotPickerProps) {
  const tick = useNow()
  const firstDay = practiceDate(now ?? tick, timeZone)
  const [day, setDay] = useState(firstDay)
  const [phase, setPhase] = useState<Phase>("loading")
  const [slots, setSlots] = useState<PatientSlot[]>([])
  // The server's answer replaces the caller's guess: it knows the window it listed in.
  const [horizonDays, setHorizonDays] = useState(maxHorizonDays)

  useEffect(() => {
    let cancelled = false

    async function load() {
      setPhase("loading")
      const result = await getPatientSlots({
        token,
        date: day,
        durationMinutes,
        sessionType,
        appointmentId,
      })
      if (cancelled) return
      if (!result.ok) {
        if (result.status === 403) {
          onBookingClosed()
          return
        }
        setPhase("error")
        return
      }
      setSlots(result.data.slots)
      setHorizonDays(result.data.maxHorizonDays)
      setPhase("ready")
    }

    void load()
    return () => {
      cancelled = true
    }
    // `onBookingClosed` is deliberately absent: it is a parent callback whose
    // identity changes every render, and depending on it would refetch the
    // day on each one.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, day, durationMinutes, sessionType, appointmentId])

  const offset = daysBetween(firstDay, day)
  const canGoBack = offset > 0
  const canGoForward = offset < horizonDays

  /**
   * Move the picker, and stop showing the day being left in the same render.
   *
   * The heading changes the moment the day does, while the fetch that
   * replaces the grid is an effect. Without this the picker spends a frame
   * offering one day's openings under another day's name — a patient could
   * click a time that is not on the day they are looking at.
   */
  function step(days: number) {
    setPhase("loading")
    setDay((current) => addDays(current, days))
  }

  return (
    <div data-testid="appointments-slot-picker" className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={!canGoBack}
          aria-label="Previous day"
          data-testid="appointments-slots-prev"
          onClick={() => step(-1)}
        >
          <ChevronLeft className="size-4" aria-hidden="true" />
        </Button>
        <span data-testid="appointments-slots-day" className="text-sm font-medium text-neutral-900">
          {formatDayHeading(day, timeZone)}
        </span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={!canGoForward}
          aria-label="Next day"
          data-testid="appointments-slots-next"
          onClick={() => step(1)}
        >
          <ChevronRight className="size-4" aria-hidden="true" />
        </Button>
      </div>

      {phase === "loading" ? (
        <div data-testid="appointments-slots-loading" className="flex justify-center py-6">
          <Loader2 className="size-5 animate-spin text-neutral-400" aria-hidden="true" />
          <span className="sr-only">Loading…</span>
        </div>
      ) : phase === "error" ? (
        <p data-testid="appointments-slots-error" className="text-sm text-neutral-600">
          {SLOTS_FAILED}
        </p>
      ) : slots.length === 0 ? (
        <p data-testid="appointments-slots-empty" className="text-sm text-neutral-600">
          {NO_SLOTS}
        </p>
      ) : (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {slots.map((slot) => (
            <Button
              key={slot.start_at}
              type="button"
              variant="outline"
              data-testid="appointments-slot"
              onClick={() => onPick(slot)}
            >
              {formatTime(slot.start_at, timeZone)}
            </Button>
          ))}
        </div>
      )}
    </div>
  )
}
