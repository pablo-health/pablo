// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** One group meeting as a row on Today, for any Today view that lists `today_group_sessions`. */

"use client"

import Link from "next/link"
import { Users } from "lucide-react"
import { memberCount } from "@/components/groups/groupCopy"
import { Button } from "@/components/ui/button"
import { formatTime } from "@/lib/dates"
import type { CalendarGroupSession } from "@/types/groups"
import { useSessionWords } from "@/hooks/usePeopleTerm"

export function TodayGroupRow({
  session,
  timeZone,
}: {
  session: CalendarGroupSession
  timeZone: string
}) {
  const visit = useSessionWords()
  const start = new Date(session.start_at)
  const minutes = Math.round((new Date(session.end_at).getTime() - start.getTime()) / 60_000)
  const where = session.place === "video" ? "Video" : session.room
  return (
    <li className="flex items-center gap-3 py-3">
      <div className="w-20 shrink-0 font-mono text-sm text-neutral-700">
        {formatTime(start, { locale: "en-US", timeZone })}
      </div>
      <div className="flex-1 min-w-0">
        <p className="flex items-center gap-1.5 font-medium text-neutral-900">
          <Users className="h-4 w-4 shrink-0 text-neutral-500" aria-hidden />
          <span className="truncate">{session.group_name}</span>
        </p>
        <p className="text-xs text-neutral-500 truncate">
          {minutes} min · {memberCount(session)}
          {where ? ` · ${where}` : ""}
        </p>
      </div>
      {session.status === "cancelled" ? (
        <span className="text-xs px-2 py-0.5 rounded-full bg-neutral-100 text-neutral-600">
          Cancelled
        </span>
      ) : (
        <Button asChild size="sm" variant={session.status === "scheduled" ? "default" : "outline"}>
          <Link href={`/dashboard/groups/${session.group_id}/sessions/${session.id}`}>
            {session.status === "scheduled" ? `Start ${visit.one}` : "Open"}
          </Link>
        </Button>
      )}
    </li>
  )
}
