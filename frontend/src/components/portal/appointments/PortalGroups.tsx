// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The client's groups, under Appointments: each group's next meetings, who
 * leads it, "I can't make it" until a meeting starts, and the client's own
 * attendance. The server sends no roster and no count, so none can show.
 *
 * A failed fetch shows nothing: the appointments above do not depend on it.
 */

"use client"

import { useState } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { Loader2 } from "lucide-react"
import { AttendanceShapes } from "@/components/groups/AttendanceShapes"
import { Button } from "@/components/ui/button"
import {
  excuseFromGroupSession,
  getPatientGroups,
  type PortalGroup,
  type PortalGroupMeeting,
} from "@/lib/api/patientAppointments"
import { DEFAULT_JOIN_WINDOW_MINUTES, withinJoinWindow } from "./AppointmentsList"
import {
  ACTION_FAILED,
  CANT_MAKE_IT,
  EXCUSED,
  GROUPS_HEADING,
  IN_PERSON,
  JOIN,
  ONLINE,
  YOUR_ATTENDANCE,
  ledBy,
} from "./appointmentsCopy"
import { formatWhen } from "./formatting"
import { useNow } from "@/hooks/useNow"

export const groupsKey = (token: string) => ["patient-appointments", "groups", token] as const

export interface PortalGroupsProps {
  token: string
  timeZone: string
  joinWindowMinutes?: number
  /** Fixed "now" for tests; defaults to the real clock. */
  now?: Date
}

function place(group: PortalGroup): string {
  if (group.place === "video") return ONLINE
  return group.room ? `${IN_PERSON}, ${group.room}` : IN_PERSON
}

export function PortalGroups({
  token,
  timeZone,
  joinWindowMinutes = DEFAULT_JOIN_WINDOW_MINUTES,
  now,
}: PortalGroupsProps) {
  const queryClient = useQueryClient()
  const tick = useNow()
  const clock = now ?? tick
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const groups = useQuery({ queryKey: groupsKey(token), queryFn: () => getPatientGroups(token) })

  if (!groups.data?.ok || groups.data.data.length === 0) return null

  async function excuse(group: PortalGroup, meeting: PortalGroupMeeting) {
    setBusy(meeting.start_at)
    setError(null)
    const result = await excuseFromGroupSession({
      token,
      groupId: group.group_id,
      startAt: meeting.start_at,
    })
    setBusy(null)
    if (!result.ok) {
      setError(result.code === "STEP_UP_REQUIRED" && result.message ? result.message : ACTION_FAILED)
    }
    void queryClient.invalidateQueries({ queryKey: groupsKey(token) })
  }

  function row(group: PortalGroup, meeting: PortalGroupMeeting) {
    const joinable =
      group.place === "video" &&
      Boolean(group.video_link) &&
      !meeting.excused &&
      withinJoinWindow(meeting, clock, joinWindowMinutes)
    return (
      <li
        key={meeting.start_at}
        data-testid="group-meeting"
        className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-neutral-200 p-3"
      >
        <span className="text-sm font-medium text-neutral-900">
          {formatWhen(meeting.start_at, timeZone)}
        </span>
        {meeting.excused && <span className="text-sm text-neutral-600">{EXCUSED}</span>}
        {joinable && group.video_link && (
          <Button asChild size="sm" data-testid="group-meeting-join">
            <a href={group.video_link} target="_blank" rel="noreferrer">
              {JOIN}
            </a>
          </Button>
        )}
        {meeting.can_excuse && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy === meeting.start_at}
            data-testid="group-meeting-excuse"
            onClick={() => void excuse(group, meeting)}
          >
            {busy === meeting.start_at ? (
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            ) : (
              CANT_MAKE_IT
            )}
          </Button>
        )}
      </li>
    )
  }

  return (
    <section data-testid="portal-groups" className="space-y-4">
      <h2 className="text-sm font-semibold text-neutral-900">{GROUPS_HEADING}</h2>
      {error !== null && (
        <p data-testid="portal-groups-error" className="text-sm text-red-600">
          {error}
        </p>
      )}
      {groups.data.data.map((group) => (
        <div key={group.group_id} data-testid="portal-group" className="space-y-2">
          <div>
            <p className="font-medium text-neutral-900">{group.name}</p>
            <p className="text-sm text-neutral-600">
              {[place(group), group.leaders.length > 0 ? ledBy(group.leaders) : null]
                .filter(Boolean)
                .join(" · ")}
            </p>
          </div>
          {group.upcoming.length > 0 && (
            <ul className="space-y-2">{group.upcoming.map((m) => row(group, m))}</ul>
          )}
          {group.attendance.length > 0 && (
            <div className="space-y-1">
              <p className="text-sm text-neutral-700">{YOUR_ATTENDANCE}</p>
              <AttendanceShapes recent={group.attendance} />
            </div>
          )}
        </div>
      ))}
    </section>
  )
}
