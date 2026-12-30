// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** The groups the clinician leads (every group, for an admin), with each one's next session. */

"use client"

import Link from "next/link"
import { Button } from "@/components/ui/button"
import { useGroups } from "@/hooks/useGroups"
import type { Group } from "@/types/groups"
import type { SessionWords } from "@/lib/peopleTerm"
import { kindLabel, nextMeeting, weeklyTime } from "./groupCopy"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import { useNow } from "@/hooks/useNow"

function nextLine(group: Group, now: Date, visit: SessionWords): string {
  if (group.status === "ended") return "Ended"
  const next = nextMeeting(group, now)
  if (!next) return `No more ${visit.many}`
  return next.toLocaleString(undefined, {
    timeZone: group.time_zone,
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  })
}

export function GroupList() {
  const { data, isLoading, error } = useGroups()
  const visit = useSessionWords()
  const now = useNow()

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-display font-semibold text-neutral-900">Groups</h1>
          <p className="mt-1 text-sm text-neutral-600">Weekly groups and who is in them.</p>
        </div>
        <Button asChild>
          <Link href="/dashboard/groups/new">New group</Link>
        </Button>
      </div>

      {isLoading ? (
        <div className="card py-12 text-center text-neutral-500">Loading groups...</div>
      ) : error ? (
        <div className="card py-12 text-center text-red-600">Groups could not be loaded.</div>
      ) : !data || data.groups.length === 0 ? (
        <div className="card py-12 text-center text-neutral-600">No groups yet.</div>
      ) : (
        <ul className="card divide-y divide-border p-0">
          {data.groups.map((g) => (
            <li key={g.id} data-testid="group-row">
              <Link
                href={`/dashboard/groups/${g.id}`}
                className="grid gap-1 px-5 py-4 hover:bg-neutral-50 sm:grid-cols-4 sm:items-center"
              >
                <span className="font-semibold text-neutral-900">{g.name}</span>
                <span className="text-sm text-neutral-600">
                  {kindLabel(g.kind)} · {weeklyTime(g)}
                </span>
                <span className="text-sm text-neutral-700">Next: {nextLine(g, now, visit)}</span>
                <span className="text-sm text-neutral-700">
                  {g.active_count} of {g.capacity} members
                  {g.waitlist_count > 0 && `, ${g.waitlist_count} waiting`}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
