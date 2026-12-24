// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterAll, beforeAll, describe, it, expect } from "vitest"
import type { AvailabilityRule } from "@/types/availability"
import { timeOffDates } from "../availabilitySummary"

function rule(rule_type: AvailabilityRule["rule_type"], params: Record<string, unknown>): AvailabilityRule {
  return { id: "r", user_id: "u", rule_type, enforcement: "hard", params, created_at: null, updated_at: null }
}

const range = (start_date: string, end_date: string) => timeOffDates(rule("block_date_range", { start_date, end_date }))

describe("timeOffDates", () => {
  // West of UTC, reading "2027-01-21" as a UTC instant lands on Jan 20.
  const tz = process.env.TZ
  beforeAll(() => {
    process.env.TZ = "America/New_York"
  })
  afterAll(() => {
    process.env.TZ = tz
  })

  it("says a range in plain dates, the year once", () => {
    expect(range("2027-01-21", "2027-01-28")).toBe("Jan 21\u2009–\u200928, 2027")
    expect(range("2027-01-28", "2027-02-03")).toBe("Jan 28\u2009–\u2009Feb 3, 2027")
    expect(range("2026-12-28", "2027-01-04")).toBe("Dec 28, 2026\u2009–\u2009Jan 4, 2027")
  })

  it("says one day with its weekday, on the date stored and not the day before", () => {
    expect(range("2027-01-21", "2027-01-21")).toBe("Thu, Jan 21, 2027")
    expect(timeOffDates(rule("block_specific_dates", { dates: ["2027-01-21", "2027-02-05"] }))).toBe(
      "Thu, Jan 21, 2027 · Fri, Feb 5, 2027",
    )
  })

  it("never shows an ISO date or the word blocked", () => {
    const words = [range("2027-03-01", "2027-03-05"), timeOffDates(rule("block_specific_dates", { dates: ["2027-03-01"] }))]
    for (const w of words) {
      expect(w).not.toMatch(/\d{4}-\d{2}-\d{2}/)
      expect(w).not.toMatch(/blocked/i)
    }
  })
})
