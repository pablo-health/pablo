// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { weekWindow } from "@/hooks/usePracticeCalendar"
import { currentMonthWindow } from "@/hooks/usePracticeSummary"
import { getPracticeCalendar, getPracticeSummary } from "../practiceOverview"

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

describe("getPracticeCalendar", () => {
  it("asks for Monday's midnight to the next Monday's, each with a UTC offset, and returns the blocks", async () => {
    const block = {
      id: "appt-1",
      kind: "appointment",
      clinician_ids: ["clin-ana"],
      start_at: "2026-12-14T15:00:00Z",
      end_at: "2026-12-14T15:50:00Z",
      status: "confirmed",
      patient_id: null,
      first_name: null,
      last_name: null,
      group_name: null,
    }
    get.mockResolvedValue({ blocks: [block] })

    const result = await getPracticeCalendar(weekWindow("2026-12-14", "America/New_York"))

    const [url] = get.mock.calls[0] as [string]
    expect(url.startsWith("/api/practice/calendar?")).toBe(true)
    const params = new URLSearchParams(url.split("?")[1])
    expect(params.get("start")).toBe("2026-12-14T05:00:00.000Z")
    expect(params.get("end")).toBe("2026-12-21T05:00:00.000Z")
    expect([...params.keys()]).toEqual(["start", "end"])
    expect(result.blocks).toEqual([block])
  })

  it("keeps a week across a daylight-saving change on local midnights", () => {
    // Clocks go back on Sunday 2026-11-01 in New York.
    expect(weekWindow("2026-10-26", "America/New_York")).toEqual({
      start: "2026-10-26T04:00:00.000Z",
      end: "2026-11-02T05:00:00.000Z",
    })
  })
})
