// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * How much of colleagues' calendars each clinician sees, set by the practice
 * owner or an admin. Hidden for everyone else: the list is a 403 for them.
 */

"use client"

import { User } from "lucide-react"

import { useCalendarVisibility, useSetCalendarVisibility } from "@/hooks/useCalendarVisibility"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import type { CalendarVisibilityLevel } from "@/lib/api/calendarVisibility"
import { ListRow } from "./ui"

const LEVELS: { value: CalendarVisibilityLevel; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "availability", label: "Busy times only" },
  { value: "full", label: "Full" },
]

export function CalendarVisibilitySection() {
  const { data } = useCalendarVisibility()
  const update = useSetCalendarVisibility()
  const people = usePeopleTerm()
  const rows = data?.clinicians ?? []
  if (rows.length < 2) return null

  return (
    <section aria-label="Colleagues' calendars" className="border-t border-border pt-4">
      <h3 className="text-[12.5px] font-medium text-muted-foreground">Colleagues&apos; calendars</h3>
      <p className="mb-1 mt-0.5 text-[12.5px] text-muted-foreground">
        Full shows a {people.one}&apos;s name only to a clinician who already has their chart.
      </p>
      <ul>
        {rows.map((clinician) => {
          const name = clinician.name?.trim() || clinician.email
          return (
            <ListRow key={clinician.user_id} icon={User} title={name}>
              {clinician.sees_whole_practice ? (
                <span className="text-[12.5px] text-muted-foreground">Sees the whole practice</span>
              ) : (
                <select
                  aria-label={`What ${name} sees of colleagues' calendars`}
                  className="rounded-md border border-border bg-background px-2 py-1 text-sm"
                  value={clinician.level}
                  disabled={update.isPending}
                  onChange={(e) =>
                    update.mutate({
                      userId: clinician.user_id,
                      level: e.target.value as CalendarVisibilityLevel,
                    })
                  }
                >
                  {LEVELS.map((level) => (
                    <option key={level.value} value={level.value}>
                      {level.label}
                    </option>
                  ))}
                </select>
              )}
            </ListRow>
          )
        })}
      </ul>
      {update.isError && (
        <p role="alert" className="text-sm text-destructive">
          That didn&apos;t save. Try again.
        </p>
      )}
    </section>
  )
}
