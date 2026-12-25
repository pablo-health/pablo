// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { editorialStatusMeta, groupStatusMeta } from "@/components/calendar/editorial/status"
import type { CalendarBlock } from "@/lib/api/practiceOverview"
import { civilDate, formatCivilDate, formatTime } from "@/lib/dates"
import type { GroupSessionStatus } from "@/types/groups"

const DAY_HEADING: Intl.DateTimeFormatOptions = { weekday: "short", month: "short", day: "numeric" }

/**
 * One week of the practice, a column per day. A block sits on the day it
 * starts in `timeZone`. Names of the people seen come only from the block;
 * a busy block reads "Busy", and only a covered visit can be opened.
 */
export function PracticeWeek({
  days,
  blocks,
  clinicianNames,
  timeZone,
  onOpenVisit,
}: {
  /** The week's days, "YYYY-MM-DD", Monday first. */
  days: string[]
  blocks: CalendarBlock[]
  clinicianNames: Map<string, string>
  timeZone: string
  onOpenVisit?: (appointmentId: string) => void
}) {
  const byDay = new Map<string, CalendarBlock[]>(days.map((day) => [day, []]))
  for (const block of blocks) byDay.get(civilDate(new Date(block.start_at), timeZone))?.push(block)

  return (
    <div className="grid grid-cols-1 md:grid-cols-7 gap-3">
      {days.map((day) => (
        <section key={day} aria-label={formatCivilDate(day, DAY_HEADING)} className="min-w-0">
          <h2 className="text-sm font-semibold text-neutral-700 mb-2">
            {formatCivilDate(day, DAY_HEADING)}
          </h2>
          <ul className="space-y-2">
            {byDay.get(day)!.map((block, i) => (
              <BlockCard
                key={`${block.kind}-${block.id ?? i}`}
                block={block}
                clinicianNames={clinicianNames}
                timeZone={timeZone}
                onOpenVisit={onOpenVisit}
              />
            ))}
          </ul>
        </section>
      ))}
    </div>
  )
}

function BlockCard({
  block,
  clinicianNames,
  timeZone,
  onOpenVisit,
}: {
  block: CalendarBlock
  clinicianNames: Map<string, string>
  timeZone: string
  onOpenVisit?: (appointmentId: string) => void
}) {
  const people = usePeopleTerm()
  const clinicians = block.clinician_ids
    .map((id) => clinicianNames.get(id) ?? "Unnamed clinician")
    .join(", ")
  const time = `${formatTime(block.start_at, { timeZone })} – ${formatTime(block.end_at, { timeZone })}`
  if (block.kind === "busy") {
    return (
      <li
        data-testid="practice-block"
        className="rounded-md border-l-4 border-neutral-300 bg-neutral-100 p-2 text-sm text-neutral-700"
      >
        <p className="font-medium">{time}</p>
        <p>Busy</p>
        <p className="text-xs">{clinicians}</p>
      </li>
    )
  }
  const status =
    block.kind === "group"
      ? groupStatusMeta(block.status as GroupSessionStatus)
      : editorialStatusMeta(block.status ?? "confirmed")
  const who =
    block.kind === "group"
      ? `Group: ${block.group_name ?? ""}`.trim()
      : block.first_name
        ? [block.first_name, block.last_name].filter(Boolean).join(" ")
        : people.One
  const { Icon } = status

  return (
    <li
      data-testid="practice-block"
      className={`rounded-md border-l-4 p-2 text-sm ${block.status === "cancelled" ? "opacity-60 line-through" : ""}`}
      style={{ background: status.bg, color: status.fg, borderColor: status.rail }}
    >
      <p className="font-medium">{time}</p>
      <p>{who}</p>
      <p className="text-xs">{clinicians}</p>
      <p className="text-xs flex items-center gap-1">
        <Icon aria-hidden className="h-3 w-3" />
        {status.label}
      </p>
      {block.covered && block.id && onOpenVisit && (
        <button
          type="button"
          className="mt-1 text-xs underline"
          onClick={() => onOpenVisit(block.id!)}
        >
          Open the visit
        </button>
      )}
    </li>
  )
}
