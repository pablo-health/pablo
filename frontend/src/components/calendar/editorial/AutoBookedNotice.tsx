// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { format } from "date-fns"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"
import {
  useAutoBooked,
  useAcknowledgeAutoBooked,
  useUndoAutoBooked,
} from "@/hooks/useOutsideSessions"
import { useReadOnlyMode } from "@/lib/access/readOnlyMode"
import { NoticeButton } from "./GoogleChangeNotice"

/**
 * The sessions booked automatically because an event's title named the
 * client, above the grid until the clinician has looked.
 *
 * The first read after connecting a calendar can book a dozen at once, and
 * none of them asked, so each is listed with its client and time and can be
 * undone. Undo is the ordinary cancel: the event stays answered, so the next
 * read leaves it cancelled. OK acknowledges them: the list clears, the
 * sessions stay booked, and each keeps the record that it was booked
 * automatically.
 */
export function AutoBookedNotice() {
  const people = usePeopleTerm()
  const visit = useSessionWords()
  const { data } = useAutoBooked()
  const undo = useUndoAutoBooked()
  const acknowledge = useAcknowledgeAutoBooked()
  const { readOnly } = useReadOnlyMode()
  const [open, setOpen] = useState(true)
  const sessions = data?.sessions ?? []
  if (sessions.length === 0) return null
  const pending = undo.isPending || acknowledge.isPending
  // These were already booked wherever the event came from; Pablo only adds
  // them to its own calendar, so the notice says "added", never "booked".
  // Google is named so "your calendar" isn't read as Pablo's own.
  const from = sessions.every((s) => s.source === "google_calendar")
    ? "your Google Calendar"
    : sessions.every((s) => s.source.startsWith("ical:"))
      ? "your calendar feed"
      : "your calendars"

  return (
    <div
      role="status"
      data-testid="auto-booked"
      className="flex flex-col gap-2 rounded-lg px-4 py-2.5 text-sm"
      style={{
        backgroundColor: "var(--ed-canvas-elev)",
        color: "var(--ed-ink)",
        border: "1px solid var(--ed-hairline-strong)",
      }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <p className="mr-auto font-medium">
          {sessions.length === 1
            ? `Pablo added ${visit.aOne} from ${from}`
            : `Pablo added ${sessions.length} ${visit.many} from ${from}`}
        </p>
        <NoticeButton disabled={pending} onClick={() => setOpen((o) => !o)}>
          {open ? "Hide" : "Show"}
        </NoticeButton>
        <NoticeButton
          disabled={pending || readOnly}
          onClick={() => acknowledge.mutate(sessions.map((s) => s.appointment_id))}
        >
          OK
        </NoticeButton>
      </div>
      {open && (
        <>
          <p className="text-xs" style={{ color: "var(--ed-ink-muted)" }}>
            Each one showed a {people.one}&rsquo;s full name.
          </p>
          <ul aria-label={`${visit.Many} Pablo added`} className="flex flex-col gap-1.5">
            {sessions.map((session) => (
              <li
                key={session.appointment_id}
                data-testid="auto-booked-row"
                className="flex flex-wrap items-center gap-2"
              >
                <span className="mr-auto">
                  <span className="font-medium">{session.client_name}</span>,{" "}
                  {format(new Date(session.start_at), "EEE MMM d, h:mm a")}
                </span>
                <button
                  type="button"
                  disabled={pending || readOnly}
                  onClick={() => undo.mutate(session.appointment_id)}
                  aria-label={`Undo ${session.client_name}, ${format(new Date(session.start_at), "EEE MMM d, h:mm a")}`}
                  className="rounded-full px-3 py-1 text-[12.5px] font-bold disabled:opacity-50"
                  style={{ border: "1px solid currentColor" }}
                >
                  Undo
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}
