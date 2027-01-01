// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect } from "vitest"
import { mondayOf, weekLetter } from "../weekLetter"

// The engine's own cases (backend test_availability_two_week_pattern.py), same anchor.
const ANCHOR = "2027-01-04"

describe("weekLetter", () => {
  it.each([
    ["2027-01-04", "a"],
    ["2027-01-11", "b"],
    ["2026-12-28", "b"],
    ["2026-12-21", "a"],
    ["2027-03-08", "b"],
    ["2027-03-14", "b"], // spring forward
    ["2027-03-15", "a"],
    ["2027-11-01", "b"],
    ["2027-11-07", "b"], // fall back
    ["2027-11-08", "a"],
  ])("%s is Week %s", (day, letter) => {
    expect(weekLetter(day, ANCHOR)).toBe(letter)
  })

  it("changes on every Monday and no other day", () => {
    const first = Date.UTC(2026, 5, 1)
    for (let n = 1; n < 800; n += 1) {
      const day = new Date(first + n * 86_400_000).toISOString().slice(0, 10)
      const before = new Date(first + (n - 1) * 86_400_000).toISOString().slice(0, 10)
      const isMonday = new Date(`${day}T12:00:00Z`).getUTCDay() === 1
      expect(weekLetter(day, ANCHOR) !== weekLetter(before, ANCHOR), day).toBe(isMonday)
    }
  })

  it("reads an anchor given mid-week as its Monday", () => {
    for (let n = -60; n < 60; n += 1) {
      const day = new Date(Date.UTC(2027, 0, 4) + n * 86_400_000).toISOString().slice(0, 10)
      expect(weekLetter(day, "2027-01-06")).toBe(weekLetter(day, ANCHOR))
    }
  })

  it("finds the Monday of a week", () => {
    expect(mondayOf("2027-01-04")).toBe("2027-01-04")
    expect(mondayOf("2027-01-10")).toBe("2027-01-04")
    expect(mondayOf("2027-03-14")).toBe("2027-03-08")
  })
})
