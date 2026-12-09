// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { CSSProperties } from "react"
import { GOOGLE_SYNC_STATUS, type AppointmentResponse } from "@/types/scheduling"
import { CalendarClock, Repeat, Video } from "lucide-react"
import { format } from "date-fns"
import { calendarShowing, editorialStatusMeta, heldLabel } from "./status"

/** Below this rendered height (px) a block drops to its tightest form. */
export const EVENT_MICRO_PX = 30
/** Below this rendered height (px) a block hides its time subline + video icon. */
export const EVENT_COMPACT_PX = 44

interface EditorialEventCardProps {
  appointment: AppointmentResponse
  patientName: string | undefined
  /** Optional direct click handler. In week/day views click/dblclick are
   * disambiguated by the surrounding {@link EditorialEventWrapper} instead. */
  onClick?: (appointment: AppointmentResponse) => void
  /** Shortest blocks (height < 30px): single line, no time subline, tight padding. */
  micro?: boolean
  /** Short blocks (height < 44px): full name, but no time subline or video icon. */
  compact?: boolean
}

/** Two-line clamp for normal/tall blocks; single-line ellipsis for micro. */
const NAME_STYLE: CSSProperties = {
  display: "-webkit-box",
  WebkitLineClamp: 2,
  WebkitBoxOrient: "vertical",
  overflow: "hidden",
  wordBreak: "break-word",
  fontSize: 12,
  fontWeight: 600,
  lineHeight: 1.22,
}

const MICRO_NAME_STYLE: CSSProperties = {
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
  fontSize: 12,
  fontWeight: 600,
  lineHeight: 1.22,
}

export function EditorialEventCard({
  appointment,
  patientName,
  onClick,
  micro,
  compact,
}: EditorialEventCardProps) {
  const showing = calendarShowing(appointment)
  const meta = editorialStatusMeta(showing)
  const start = new Date(appointment.start_at)
  const end = new Date(appointment.end_at)
  const title = patientName ?? appointment.title
  const cancelled = showing === "cancelled"
  const showMeta = !compact && !micro
  // A held time and a skipped week say so in words as well as in how they
  // are drawn, at every size with room for a second line.
  const note =
    showing === "pending"
      ? heldLabel(appointment.pending_expires_at)
      : showing === "skipped"
        ? meta.label
        : null
  const treatment =
    showing === "pending" ? " ed-held" : showing === "skipped" ? " ed-skipped" : ""
  // A move in Google Calendar that couldn't be followed. Shown at every size:
  // it is the one thing on the card asking for a decision.
  const googleDiffers =
    appointment.google_sync_status === GOOGLE_SYNC_STATUS.externalChange

  // Clock times are the device's zone, the grid's zone, so a card sits where
  // its time reads; GridZoneNote names that zone when the setting differs.
  return (
    <button
      type="button"
      onClick={onClick ? () => onClick(appointment) : undefined}
      className={`ed-event group relative flex h-full w-full flex-col items-start overflow-hidden text-left${treatment}`}
      style={{
        padding: micro ? "2px 7px 2px 9px" : "5px 9px 5px 11px",
        backgroundColor: meta.bg,
        color: meta.fg,
        textDecoration: cancelled ? "line-through" : undefined,
      }}
      aria-label={`${title} at ${format(start, "h:mm a")} — ${note ?? meta.label}${
        googleDiffers ? " — Google Calendar has a different time" : ""
      }`}
    >
      {/* 3px colored rail is the sole status cue on the card — icons removed. */}
      <span
        aria-hidden
        className="ed-event-rail absolute left-0 top-0 h-full w-[3px]"
        style={{ backgroundColor: meta.rail }}
      />
      <div className="flex w-full min-w-0 items-start gap-1.5 pl-[3px]">
        <div className="min-w-0 flex-1">
          <div style={micro ? MICRO_NAME_STYLE : NAME_STYLE}>{title}</div>
          {showMeta && (
            <div className="mt-px text-[10px] uppercase tracking-[0.05em] opacity-[0.72]">
              {format(start, "h:mm")} – {format(end, "h:mm a")}
            </div>
          )}
          {note && !micro && (
            <div
              data-testid="event-note"
              className="mt-px text-[10px] font-semibold tracking-[0.02em] opacity-[0.85]"
            >
              {note}
            </div>
          )}
        </div>
        {googleDiffers && (
          <CalendarClock
            data-testid="google-change-marker"
            className="mt-px h-3 w-3 shrink-0"
            aria-hidden
          />
        )}
        {appointment.recurring_appointment_id && showMeta && (
          <Repeat className="mt-px h-3 w-3 shrink-0 opacity-60" aria-hidden />
        )}
        {appointment.video_link && showMeta && (
          <Video className="mt-px h-3 w-3 shrink-0 opacity-60" aria-hidden />
        )}
      </div>
    </button>
  )
}
