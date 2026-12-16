// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, describe, expect, it } from "vitest"
import type { AttendanceStatus } from "@/types/groups"
import { sessionWords } from "@/lib/peopleTerm"
import { attendanceLabel, memberCount, nextMeeting } from "../groupCopy"

const visit = sessionWords("clients")

const marks = (...statuses: AttendanceStatus[]) =>
  statuses.map((status, i) => ({ start_at: `2026-11-${10 + i}T18:00:00Z`, status }))

describe("attendanceLabel", () => {
  it("names the run a member is on now", () => {
    expect(attendanceLabel([], visit)).toBe("No sessions yet")
    expect(attendanceLabel(marks(...Array<AttendanceStatus>(8).fill("present")), visit)).toBe("8 in a row")
    expect(attendanceLabel(marks("absent", "present", "late"), visit)).toBe("2 in a row")
    expect(attendanceLabel(marks("absent", "present"), visit)).toBe("Came last time")
    expect(attendanceLabel(marks("present", "present", "absent", "excused"), visit)).toBe(
      "Missed the last 2",
    )
    expect(attendanceLabel(marks("present", "absent"), visit)).toBe("Missed the last one")
  })

  it("says appointments for a practice that sees patients", () => {
    expect(attendanceLabel([], sessionWords("patients"))).toBe("No appointments yet")
  })
})

describe("nextMeeting", () => {
  const group = {
    status: "active" as const,
    weekday: 1, // Tuesday
    start_time: "18:00:00",
    starts_on: "2026-12-01",
    ends_on: null,
    time_zone: "UTC",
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

  describe("in a browser in another zone", () => {
    const ORIGINAL_TZ = process.env.TZ
    afterEach(() => {
      process.env.TZ = ORIGINAL_TZ
    })

    it("is 6 PM on the group's own calendar, not the browser's", () => {
      process.env.TZ = "America/Los_Angeles"
      const newYork = { ...group, time_zone: "America/New_York" }
      // Tuesday 15 December, 2 PM in Los Angeles: 5 PM in New York.
      const next = nextMeeting(newYork, new Date("2026-12-15T22:00:00Z"))
      expect(next?.toISOString()).toBe("2026-12-15T23:00:00.000Z")
      expect(
        next?.toLocaleTimeString("en-US", { timeZone: "America/New_York", timeStyle: "short" }),
      ).toBe("6:00 PM")
      // 4 PM in Los Angeles is 7 PM in New York: this week's has begun.
      const later = nextMeeting(newYork, new Date("2026-12-16T00:00:00Z"))
      expect(later?.toISOString()).toBe("2026-12-22T23:00:00.000Z")
    })

    it("counts the first day and the last on the group's calendar", () => {
      process.env.TZ = "America/Los_Angeles"
      // Monday 9 PM in Los Angeles is already Tuesday in Auckland.
      const auckland = {
        ...group,
        time_zone: "Pacific/Auckland",
        starts_on: "2026-12-15",
        ends_on: "2026-12-15",
      }
      const next = nextMeeting(auckland, new Date("2026-12-15T05:00:00Z"))
      expect(next?.toISOString()).toBe("2026-12-15T05:00:00.000Z")
    })
  })
})

describe("memberCount", () => {
  it("says how many belong before the session and how many came after", () => {
    const counts = { present_count: 6, active_count: 8 }
    expect(memberCount({ ...counts, status: "scheduled" })).toBe("8 members")
    expect(memberCount({ ...counts, status: "ended" })).toBe("6 of 8 members")
    expect(memberCount({ ...counts, status: "in_progress" }, true)).toBe("6 of 8")
    expect(memberCount({ present_count: 0, active_count: 1, status: "scheduled" })).toBe("1 member")
  })
})
