// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterAll, beforeAll, describe, it, expect } from "vitest"
import type { AvailabilityRule } from "@/types/availability"
import { sessionWords } from "@/lib/peopleTerm"
import { summarize, timeOffDates } from "../availabilitySummary"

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
      "Thu, Jan 21, 2027; Fri, Feb 5, 2027",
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

describe("summarize", () => {
  const clients = sessionWords("clients")
  const patients = sessionWords("patients")

  it("counts visits in the practice's word", () => {
    expect(summarize(rule("max_per_day", { max: 1 }), clients)).toBe("Max 1 session per day")
    expect(summarize(rule("max_per_week", { max: 20 }), patients)).toBe("Max 20 appointments per week")
  })

  it("calls time kept free around a visit a break", () => {
    expect(summarize(rule("buffer_before", { minutes: 10 }), clients)).toBe("10 min break before each session")
    expect(summarize(rule("buffer_after", { minutes: 5 }), patients)).toBe("5 min break after each appointment")
  })

  it("says start times the way the limits card offers them", () => {
    expect(summarize(rule("session_defaults", { duration_minutes: 50, alignment: "half_hour" }), clients)).toBe(
      "50 min sessions, every half hour",
    )
  })

  it("says a flexible break's window in words, not with a dash", () => {
    const lunch = { label: "Lunch", duration_minutes: 30, window_start: "11:30", window_end: "14:00", days_of_week: [0, 1, 2, 3, 4] }
    expect(summarize(rule("floating_block", lunch), clients)).toBe(
      "Lunch: 30 min free between 11:30 AM and 2:00 PM, weekdays",
    )
  })
})
