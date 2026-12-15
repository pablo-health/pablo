// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { currentMonthWindow } from "@/hooks/usePracticeSummary"
import { getPracticeSummary } from "../practiceOverview"

const get = vi.hoisted(() => vi.fn())

vi.mock("../client", () => ({ get: (...args: unknown[]) => get(...args) }))

beforeEach(() => {
  get.mockReset()
  get.mockResolvedValue({ clinicians: [], unattributed_collected_cents: 0 })
})

function calledParams(): URLSearchParams {
  const [url] = get.mock.calls[0] as [string]
  expect(url.startsWith("/api/practice/summary?")).toBe(true)
  return new URLSearchParams(url.split("?")[1])
}

describe("getPracticeSummary", () => {
  it("asks for this month, from the first midnight to the next month's, with note_days=3", async () => {
    await getPracticeSummary(
      currentMonthWindow("America/New_York", new Date("2026-12-15T13:00:00Z")),
    )

    const params = calledParams()
    expect(params.get("start")).toBe("2026-12-01T05:00:00.000Z")
    expect(params.get("end")).toBe("2027-01-01T05:00:00.000Z")
    expect(params.get("note_days")).toBe("3")
  })

  it("reads the month in the given zone, not UTC", async () => {
    // 03:00 UTC on April 1 is still March 31 in New York.
    await getPracticeSummary(
      currentMonthWindow("America/New_York", new Date("2026-04-01T03:00:00Z")),
    )

    const params = calledParams()
    expect(params.get("start")).toBe("2026-03-01T05:00:00.000Z")
    // Daylight saving began in March, so the month ends an hour earlier in UTC.
    expect(params.get("end")).toBe("2026-04-01T04:00:00.000Z")
  })
})
