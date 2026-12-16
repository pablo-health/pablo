// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A member's last marks as shapes, oldest first, plus the run they are on as
 * words. The shapes differ as well as the colors (filled, ringed, hollow,
 * dash), so the row reads without color.
 */

import type { AttendanceMark, AttendanceStatus } from "@/types/groups"
import { MARK_WORDS, attendanceLabel } from "./groupCopy"
import { useSessionWords } from "@/hooks/usePeopleTerm"

function Shape({ status }: { status: AttendanceStatus }) {
  switch (status) {
    case "present":
      return <circle cx="6" cy="6" r="5" className="fill-primary-800" />
    case "late":
      return (
        <>
          <circle cx="6" cy="6" r="5" fill="none" strokeWidth="1.5" className="stroke-primary-800" />
          <circle cx="6" cy="6" r="2.5" className="fill-primary-800" />
        </>
      )
    case "excused":
      return <circle cx="6" cy="6" r="4.5" fill="none" strokeWidth="1.5" className="stroke-neutral-500" />
    default:
      return <rect x="1" y="5" width="10" height="2" rx="1" className="fill-red-700" />
  }
}

export function AttendanceShapes({ recent }: { recent: AttendanceMark[] }) {
  const visit = useSessionWords()
  return (
    <div className="flex items-center gap-3">
      <ol className="flex items-center gap-1" aria-label={`Last ${visit.many}, oldest first`}>
        {recent.map((mark) => {
          const when = new Date(mark.start_at).toLocaleDateString(undefined, {
            month: "short",
            day: "numeric",
          })
          const words = `${when}: ${MARK_WORDS[mark.status]}`
          return (
            <li key={mark.start_at} data-status={mark.status} title={words}>
              <svg width="12" height="12" viewBox="0 0 12 12" role="img" aria-label={words}>
                <Shape status={mark.status} />
              </svg>
            </li>
          )
        })}
      </ol>
      <span className="text-sm text-neutral-700" data-testid="attendance-label">
        {attendanceLabel(recent, visit)}
      </span>
    </div>
  )
}
