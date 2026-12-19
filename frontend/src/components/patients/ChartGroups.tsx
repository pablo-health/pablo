// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The client's groups, on their chart: which group, since when, and their own
 * last 8 marks. Never the roster or another member. Hidden when the client is
 * in no group.
 */

"use client"

import { AttendanceShapes } from "@/components/groups/AttendanceShapes"
import { useClientGroups } from "@/hooks/useGroups"
import { MEDIUM_DATE, formatDate } from "@/lib/dates"
import type { ClientGroup } from "@/types/groups"

function since(group: ClientGroup): string {
  const when = formatDate(group.joined_at, MEDIUM_DATE)
  if (group.membership === "waitlisted") return `On the waitlist since ${when}`
  return group.group_status === "ended" ? `Member since ${when} · Group ended` : `Member since ${when}`
}

export function ChartGroups({ patientId }: { patientId: string }) {
  const { data } = useClientGroups(patientId)
  if (!data || data.groups.length === 0) return null

  return (
    <section aria-label="Groups" className="card" data-testid="chart-groups">
      <h2 className="text-lg font-display font-semibold text-neutral-900">Groups</h2>
      <ul className="mt-3 space-y-3" role="list">
        {data.groups.map((group) => (
          <li key={group.group_id} className="space-y-1">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <span className="font-medium text-neutral-900">{group.name}</span>
              <span className="text-sm text-neutral-600">{since(group)}</span>
            </div>
            {group.membership === "active" && <AttendanceShapes recent={group.recent} />}
          </li>
        ))}
      </ul>
    </section>
  )
}
