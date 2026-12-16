// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { editorialStatusMeta, groupStatusMeta } from "@/components/calendar/editorial/status"
import type { CalendarBlock } from "@/lib/api/practiceOverview"
import { civilDate, formatCivilDate, formatTime } from "@/lib/dates"
import type { GroupSessionStatus } from "@/types/groups"

const DAY_HEADING: Intl.DateTimeFormatOptions = { weekday: "short", month: "short", day: "numeric" }

/**
 * One week of the whole practice, a column per day, read-only. A block sits on
 * the day it starts in `timeZone`. Names of the people seen come only from the block.
 */
export function PracticeWeek({
  days,
  blocks,
  clinicianNames,
  timeZone,
}: {
  /** The week's days, "YYYY-MM-DD", Monday first. */
  days: string[]
  blocks: CalendarBlock[]
  clinicianNames: Map<string, string>
  timeZone: string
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
            {byDay.get(day)!.map((block) => (
              <BlockCard
                key={`${block.kind}-${block.id}`}
                block={block}
                clinicianNames={clinicianNames}
                timeZone={timeZone}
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
}: {
  block: CalendarBlock
  clinicianNames: Map<string, string>
  timeZone: string
}) {
  const people = usePeopleTerm()
  const status =
    block.kind === "group"
      ? groupStatusMeta(block.status as GroupSessionStatus)
      : editorialStatusMeta(block.status)
  const who =
    block.kind === "group"
      ? `Group: ${block.group_name ?? ""}`.trim()
      : block.first_name
        ? [block.first_name, block.last_name].filter(Boolean).join(" ")
        : people.One
  const clinicians = block.clinician_ids
    .map((id) => clinicianNames.get(id) ?? "Unnamed clinician")
    .join(", ")
  const { Icon } = status

  return (
    <li
      data-testid="practice-block"
      className={`rounded-md border-l-4 p-2 text-sm ${block.status === "cancelled" ? "opacity-60 line-through" : ""}`}
      style={{ background: status.bg, color: status.fg, borderColor: status.rail }}
    >
      <p className="font-medium">
        {formatTime(block.start_at, { timeZone })} – {formatTime(block.end_at, { timeZone })}
      </p>
      <p>{who}</p>
      <p className="text-xs">{clinicians}</p>
      <p className="text-xs flex items-center gap-1">
        <Icon aria-hidden className="h-3 w-3" />
        {status.label}
      </p>
    </li>
  )
}
