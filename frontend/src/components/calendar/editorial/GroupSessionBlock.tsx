// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Link from "next/link"
import { format, isSameDay } from "date-fns"
import { CalendarDays, MapPin, Users, Video } from "lucide-react"
import { memberCount } from "@/components/groups/groupCopy"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import type { CalendarGroupSession } from "@/types/groups"
import { minutesSinceMidnight } from "./dateUtils"
import { EVENT_COMPACT_PX, EVENT_MICRO_PX } from "./EditorialEventCard"
import { PeekFrame, PeekRow } from "./EditorialEventPeek"
import { groupStatusMeta } from "./status"

export type PeekGroup = (session: CalendarGroupSession, anchorRect: DOMRect) => void

/** The group meetings a week or day view draws, and what a click on one does. */
export interface GroupLayer {
  sessions: CalendarGroupSession[]
  onPeek: PeekGroup
}

interface GroupSessionLayerProps {
  day: Date
  sessions: CalendarGroupSession[]
  /** First hour the grid shows; blocks are positioned from it. */
  dayStart: number
  rowHeightPx: number
  onPeek: PeekGroup
}

/**
 * One block per group meeting in a day column. Not draggable: a meeting's
 * time is the group's weekly time, changed on the group's page.
 */
export function GroupSessionLayer({
  day,
  sessions,
  dayStart,
  rowHeightPx,
  onPeek,
}: GroupSessionLayerProps) {
  return (
    <>
      {sessions
        .filter((session) => isSameDay(new Date(session.start_at), day))
        .map((session) => {
          const startMin = minutesSinceMidnight(session.start_at)
          const endMin = minutesSinceMidnight(session.end_at)
          const top = ((startMin - dayStart * 60) / 60) * rowHeightPx
          const height = Math.max(((endMin - startMin) / 60) * rowHeightPx - 2, 20)
          return (
            <div
              key={session.id}
              className="absolute z-10 px-0.5"
              style={{ top, height, left: 0, right: 0 }}
            >
              <GroupSessionCard
                session={session}
                onPeek={onPeek}
                micro={height < EVENT_MICRO_PX}
                compact={height < EVENT_COMPACT_PX}
              />
            </div>
          )
        })}
    </>
  )
}

export function GroupSessionCard({
  session,
  onPeek,
  micro,
  compact,
}: {
  session: CalendarGroupSession
  onPeek: PeekGroup
  micro?: boolean
  compact?: boolean
}) {
  const meta = groupStatusMeta(session.status)
  const start = new Date(session.start_at)
  const end = new Date(session.end_at)
  return (
    <button
      type="button"
      data-testid="group-session"
      onClick={(event) => {
        // The column underneath books a new appointment on click.
        event.stopPropagation()
        onPeek(session, event.currentTarget.getBoundingClientRect())
      }}
      className="ed-event ed-group-event relative flex h-full w-full flex-col items-start overflow-hidden text-left"
      style={{
        padding: micro ? "2px 7px 2px 9px" : "5px 9px 5px 11px",
        backgroundColor: meta.bg,
        color: meta.fg,
        textDecoration: session.status === "cancelled" ? "line-through" : undefined,
      }}
      aria-label={`${session.group_name} at ${format(start, "h:mm a")}, ${memberCount(session)} — ${meta.label}`}
    >
      <span
        aria-hidden
        className="ed-event-rail absolute left-0 top-0 h-full w-[3px]"
        style={{ backgroundColor: meta.rail }}
      />
      <div className="flex w-full min-w-0 items-center gap-1.5 pl-[3px]">
        <Users className="h-3 w-3 shrink-0" aria-hidden />
        <span className="min-w-0 truncate text-[12px] font-semibold leading-[1.22]">
          {session.group_name}
        </span>
      </div>
      {!micro && (
        <div className="mt-px whitespace-nowrap pl-[3px] text-[10px] font-semibold tracking-[0.02em] opacity-[0.85]">
          <span className="ed-members-long">{memberCount(session)}</span>
          <span className="ed-members-short">{memberCount(session, true)}</span>
        </div>
      )}
      {!micro && !compact && (
        <div className="mt-px pl-[3px] text-[10px] uppercase tracking-[0.05em] opacity-[0.72]">
          {format(start, "h:mm")} – {format(end, "h:mm a")}
        </div>
      )}
    </button>
  )
}

/** A group meeting's details, with the way into its session and into the group. */
export function GroupSessionPeek({
  session,
  anchorRect,
  onClose,
}: {
  session: CalendarGroupSession
  anchorRect: DOMRect
  onClose: () => void
}) {
  const visit = useSessionWords()
  const meta = groupStatusMeta(session.status)
  const start = new Date(session.start_at)
  const end = new Date(session.end_at)
  const PlaceIcon = session.place === "video" ? Video : MapPin
  const place = session.place === "video" ? "Video" : (session.room ?? "In person")
  return (
    <PeekFrame
      label={`${session.group_name} ${visit.one} details`}
      title={session.group_name}
      rail={meta.rail}
      anchorRect={anchorRect}
      onClose={onClose}
    >
      <span
        className="mt-2 inline-block rounded-full px-2.5 py-1 text-[11.5px] font-semibold"
        style={{ backgroundColor: meta.bg, color: meta.fg }}
      >
        {meta.label}
      </span>
      <div
        className="mt-4 flex flex-col gap-2.5 text-[14px]"
        style={{ color: "var(--ed-ink-muted)" }}
      >
        <PeekRow icon={<CalendarDays className="h-[15px] w-[15px]" />}>
          {format(start, "EEEE, MMM d")} · {format(start, "h:mm")} – {format(end, "h:mm a")}
        </PeekRow>
        <PeekRow icon={<Users className="h-[15px] w-[15px]" />}>
          Group · {memberCount(session)}
        </PeekRow>
        <PeekRow icon={<PlaceIcon className="h-[15px] w-[15px]" />}>{place}</PeekRow>
      </div>
      <div className="mt-5 flex items-center justify-end gap-2.5">
        <Link
          href={`/dashboard/groups/${session.group_id}`}
          className="rounded-full px-4 py-2 text-[13px] font-bold"
          style={{ border: "1px solid var(--ed-cta-bg)", color: "var(--ed-cta-bg)" }}
        >
          Open group
        </Link>
        <Link
          href={`/dashboard/groups/${session.group_id}/sessions/${session.id}`}
          className="rounded-full px-4 py-2 text-[13px] font-bold"
          style={{ backgroundColor: "var(--ed-cta-bg)", color: "var(--ed-cta-fg)" }}
        >
          {session.status === "scheduled" ? `Start ${visit.one}` : `Open ${visit.one}`}
        </Link>
      </div>
    </PeekFrame>
  )
}
