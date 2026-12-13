// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Words the groups screens share: kinds, places, the weekly time, and attendance labels. */

import type { AttendanceMark, AttendanceStatus, Group, GroupKind } from "@/types/groups"

export const KINDS: { value: GroupKind; label: string; notes: string }[] = [
  { value: "therapy", label: "Therapy", notes: "A shared summary and a short note for each member." },
  {
    value: "education",
    label: "Education",
    notes: "A shared summary and an attendance line for each member.",
  },
  { value: "skills", label: "Skills", notes: "A shared summary and a short note for each member." },
]

export const WEEKDAYS = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
]

export function kindLabel(kind: GroupKind): string {
  return KINDS.find((k) => k.value === kind)?.label ?? kind
}

/** "6:00 PM" from "18:00:00". */
export function clockTime(startTime: string): string {
  const [h, m] = startTime.split(":").map(Number)
  return new Date(2000, 0, 1, h, m).toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  })
}

/** "Tuesdays at 6:00 PM". */
export function weeklyTime(group: Pick<Group, "weekday" | "start_time">): string {
  return `${WEEKDAYS[group.weekday]}s at ${clockTime(group.start_time)}`
}

function isoDay(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0")
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

/** The date of the next meeting from `now`, or null when the group has ended or runs out. */
export function nextMeeting(
  group: Pick<Group, "status" | "weekday" | "start_time" | "starts_on" | "ends_on">,
  now: Date,
): Date | null {
  if (group.status === "ended") return null
  const [h, m] = group.start_time.split(":").map(Number)
  const day = new Date(now.getFullYear(), now.getMonth(), now.getDate(), h, m)
  if (isoDay(day) < group.starts_on) {
    const [y, mo, d] = group.starts_on.split("-").map(Number)
    day.setFullYear(y, mo - 1, d)
  }
  // JS weeks start on Sunday; the API's start on Monday.
  while ((day.getDay() + 6) % 7 !== group.weekday || day < now) {
    day.setDate(day.getDate() + 1)
  }
  if (group.ends_on && isoDay(day) > group.ends_on) return null
  return day
}

export const MARK_WORDS: Record<AttendanceStatus, string> = {
  present: "Came",
  late: "Came late",
  absent: "Missed",
  excused: "Excused",
}

const came = (s: AttendanceStatus) => s === "present" || s === "late"

/** The short line beside a member's last marks: the run they are on now. */
export function attendanceLabel(recent: AttendanceMark[]): string {
  if (recent.length === 0) return "No sessions yet"
  let run = 0
  const last = came(recent[recent.length - 1].status)
  for (let i = recent.length - 1; i >= 0 && came(recent[i].status) === last; i--) run++
  if (last) return run === 1 ? "Came last time" : `${run} in a row`
  return run === 1 ? "Missed the last one" : `Missed the last ${run}`
}
