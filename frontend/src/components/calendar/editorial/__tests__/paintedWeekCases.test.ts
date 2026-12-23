// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings draws the server's fold of the rules; the calendar draws
 * weekdayRanges. Both read the same cases file (backend painted_week writes
 * it), so the two pictures of a week cannot drift apart.
 */

import { describe, it, expect } from "vitest"
import cases from "@/types/paintedWeekCases.json"
import type { AvailabilityRule } from "@/types/availability"
import { weekdayRanges, type MinuteRange } from "../schedule"

/** The fold joins places into one picture of the day; join overlapping ranges the same way. */
function union(ranges: MinuteRange[]): MinuteRange[] {
  const out: MinuteRange[] = []
  for (const range of [...ranges].sort((a, b) => a.startMin - b.startMin)) {
    const last = out[out.length - 1]
    if (last && range.startMin <= last.endMin) last.endMin = Math.max(last.endMin, range.endMin)
    else out.push({ ...range })
  }
  return out
}

describe("weekdayRanges agrees with the painted week", () => {
  it("has cases to check", () => {
    expect(cases.length).toBeGreaterThanOrEqual(7)
  })

  for (const testCase of cases) {
    it(testCase.name, () => {
      const rules = testCase.rules as unknown as AvailabilityRule[]
      for (let day = 0; day < 7; day += 1) {
        const expected = (testCase.ranges as Record<string, MinuteRange[]>)[String(day)]
        expect(union(weekdayRanges(rules, day)), `weekday ${day}`).toEqual(expected)
      }
    })
  }
})
