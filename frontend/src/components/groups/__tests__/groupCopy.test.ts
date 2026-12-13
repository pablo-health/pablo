// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it } from "vitest"
import type { AttendanceStatus } from "@/types/groups"
import { attendanceLabel, nextMeeting } from "../groupCopy"

const marks = (...statuses: AttendanceStatus[]) =>
  statuses.map((status, i) => ({ start_at: `2026-11-${10 + i}T18:00:00Z`, status }))

describe("attendanceLabel", () => {
  it("names the run a member is on now", () => {
    expect(attendanceLabel([])).toBe("No sessions yet")
    expect(attendanceLabel(marks(...Array<AttendanceStatus>(8).fill("present")))).toBe("8 in a row")
    expect(attendanceLabel(marks("absent", "present", "late"))).toBe("2 in a row")
    expect(attendanceLabel(marks("absent", "present"))).toBe("Came last time")
    expect(attendanceLabel(marks("present", "present", "absent", "excused"))).toBe(
      "Missed the last 2",
    )
    expect(attendanceLabel(marks("present", "absent"))).toBe("Missed the last one")
  })
})

describe("nextMeeting", () => {
  const group = {
    status: "active" as const,
    weekday: 1, // Tuesday
    start_time: "18:00:00",
    starts_on: "2026-12-01",
    ends_on: null,
  }

  it("is the next weekday at the group's time, today included until it starts", () => {
    const tuesdayNoon = new Date(2026, 11, 15, 12, 0)
    expect(nextMeeting(group, tuesdayNoon)).toEqual(new Date(2026, 11, 15, 18, 0))
    const tuesdayNight = new Date(2026, 11, 15, 19, 0)
    expect(nextMeeting(group, tuesdayNight)).toEqual(new Date(2026, 11, 22, 18, 0))
  })

  it("waits for the first day and stops after the last", () => {
    const early = new Date(2026, 10, 1, 9, 0)
    expect(nextMeeting(group, early)).toEqual(new Date(2026, 11, 1, 18, 0))
    const late = { ...group, ends_on: "2026-12-20" }
    expect(nextMeeting(late, new Date(2026, 11, 16, 9, 0))).toBeNull()
    expect(nextMeeting({ ...group, status: "ended" }, early)).toBeNull()
  })
})
