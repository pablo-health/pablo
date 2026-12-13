// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The session screen of a group meeting, used on a tablet in the room: one
 * primary button that follows the state, and four pills per member, each one
 * tap. Pills and buttons are at least 44px tall.
 */

"use client"

import Link from "next/link"
import { useState } from "react"

import { Button } from "@/components/ui/button"
import { PabloSpinner } from "@/components/ui/PabloSpinner"
import { useChangeGroupSession, useGroupSession } from "@/hooks/useGroupSession"
import { ApiError } from "@/lib/api/client"
import {
  ATTENDANCE_INCOMPLETE,
  type AttendanceStatus,
  type GroupSessionRun as Run,
  type SessionMember,
} from "@/lib/api/groups"
import { formatTime } from "@/lib/dates"
import { cn } from "@/lib/utils"

const PILLS: { status: AttendanceStatus; label: string }[] = [
  { status: "present", label: "Present" },
  { status: "late", label: "Late" },
  { status: "absent", label: "Absent" },
  { status: "excused", label: "Excused" },
]

const TALL = "min-h-11 px-5"

interface Props {
  groupId: string
  sessionId: string
}

export function GroupSessionRun({ groupId, sessionId }: Props) {
  const { data: run, isLoading, isError } = useGroupSession(groupId, sessionId)
  const change = useChangeGroupSession(groupId, sessionId)
  const [asked, setAsked] = useState<Set<string>>(new Set())

  if (isLoading) return <PabloSpinner label="Loading the session" />
  if (isError || !run) {
    return <p className="text-sm text-neutral-700">This session could not be loaded.</p>
  }

  const open = run.status === "scheduled" || run.status === "in_progress"
  const waiting = run.members.filter((m) => asked.has(m.patient_id) && m.status === null)
  const anyUnmarked = run.members.some((m) => m.status === null)

  const end = () =>
    change.mutate(
      { kind: "end" },
      {
        onError: (error) => {
          if (error instanceof ApiError && error.code === ATTENDANCE_INCOMPLETE) {
            const unmarked = (error.details?.unmarked ?? []) as { patient_id: string }[]
            setAsked(new Set(unmarked.map((m) => m.patient_id)))
          }
        },
      },
    )

  const failure =
    change.error && !(change.error instanceof ApiError && change.error.code === ATTENDANCE_INCOMPLETE)
      ? change.error.message
      : null

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-display font-semibold text-neutral-900">{run.group_name}</h1>
          <p className="text-sm text-neutral-600 mt-1">{when(run)}</p>
        </div>
        <PrimaryAction run={run} busy={change.isPending} onStart={() => change.mutate({ kind: "start" })} onEnd={end} />
      </div>

      {waiting.length > 0 && (
        <p role="alert" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-neutral-900">
          Mark {waiting.map((m) => m.name).join(", ")} to end the session.
        </p>
      )}
      {failure && (
        <p role="alert" className="text-sm text-red-700">
          {failure}
        </p>
      )}

      {open && anyUnmarked && (
        <Button
          variant="outline"
          className={TALL}
          disabled={change.isPending}
          onClick={() => change.mutate({ kind: "everyone-here" })}
        >
          Everyone is here
        </Button>
      )}

      <ul className="divide-y divide-neutral-200 rounded-md border border-neutral-200">
        {run.members.map((member) => (
          <MemberRow
            key={member.patient_id}
            member={member}
            open={open}
            flagged={waiting.includes(member)}
            onMark={(status) => change.mutate({ kind: "mark", patientId: member.patient_id, status })}
          />
        ))}
      </ul>
    </div>
  )
}

function when(run: Run): string {
  const day = new Date(run.start_at).toLocaleDateString(undefined, {
    weekday: "long",
    month: "long",
    day: "numeric",
  })
  return `${day}, ${formatTime(run.start_at)} to ${formatTime(run.end_at)}`
}

function PrimaryAction({
  run,
  busy,
  onStart,
  onEnd,
}: {
  run: Run
  busy: boolean
  onStart: () => void
  onEnd: () => void
}) {
  if (run.status === "scheduled") {
    return (
      <Button className={TALL} disabled={busy} onClick={onStart}>
        Start session
      </Button>
    )
  }
  if (run.status === "in_progress") {
    return (
      <Button className={TALL} disabled={busy} onClick={onEnd}>
        End session
      </Button>
    )
  }
  if (run.status === "ended") {
    return (
      <Button asChild className={TALL}>
        <Link href={`/dashboard/groups/${run.group_id}/sessions/${run.id}/notes`}>Review notes</Link>
      </Button>
    )
  }
  return <p className="text-sm text-neutral-600">This session was cancelled.</p>
}

function MemberRow({
  member,
  open,
  flagged,
  onMark,
}: {
  member: SessionMember
  open: boolean
  flagged: boolean
  onMark: (status: AttendanceStatus) => void
}) {
  return (
    <li className={cn("flex flex-wrap items-center justify-between gap-3 p-3", flagged && "bg-amber-50")}>
      <div>
        <p className="font-medium text-neutral-900">{member.name}</p>
        {member.status === "late" && member.arrived_at && (
          <p className="text-sm text-neutral-600">Arrived {formatTime(member.arrived_at)}</p>
        )}
        {member.status === "excused" && member.excused_source === "portal" && (
          <p className="text-sm text-neutral-600">Excused in the portal</p>
        )}
      </div>
      <div role="group" aria-label={`Attendance for ${member.name}`} className="flex flex-wrap gap-2">
        {PILLS.map(({ status, label }) => {
          const on = member.status === status
          return (
            <button
              key={status}
              type="button"
              aria-pressed={on}
              disabled={!open}
              onClick={() => !on && onMark(status)}
              className={cn(
                "min-h-11 min-w-20 rounded-full border px-4 text-sm font-medium disabled:opacity-60",
                on
                  ? "border-primary-800 bg-primary-800 text-white"
                  : "border-neutral-300 bg-white text-neutral-800 hover:bg-neutral-50",
              )}
            >
              {label}
            </button>
          )
        })}
      </div>
    </li>
  )
}
