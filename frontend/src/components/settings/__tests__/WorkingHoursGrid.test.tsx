// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { WorkingHoursGrid } from "../WorkingHoursGrid"
import type { AvailabilityRule } from "@/types/availability"
import { practiceDayRanges } from "@/components/calendar/editorial/schedule"

const mutateCreate = vi.fn()
const mutateUpdate = vi.fn()
const mutateDelete = vi.fn()
const mutatePreferences = vi.fn()

let rulesData: AvailabilityRule[] = []

vi.mock("@/hooks/useAvailability", () => ({
  useAvailabilityRules: () => ({
    data: { data: rulesData, total: rulesData.length },
    isLoading: false,
  }),
  useCreateAvailabilityRule: () => ({ mutate: mutateCreate, isPending: false }),
  useUpdateAvailabilityRule: () => ({ mutate: mutateUpdate, isPending: false }),
  useDeleteAvailabilityRule: () => ({ mutate: mutateDelete, isPending: false }),
}))

vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => ({ data: { timezone: "America/New_York" } }),
  useUpdatePreferences: () => ({ mutate: mutatePreferences, isPending: false }),
}))

function makeRule(overrides: Partial<AvailabilityRule> = {}): AvailabilityRule {
  return {
    id: "rule_1",
    user_id: "user_1",
    rule_type: "working_hours",
    enforcement: "hard",
    params: { day_of_week: 0, start: "09:00", end: "17:00" },
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

describe("WorkingHoursGrid", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    rulesData = []
  })

  it("shows all seven days, off by default with no rules", () => {
    render(<WorkingHoursGrid />)

    for (const day of ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]) {
      expect(screen.getByRole("switch", { name: `${day} on` })).toHaveAttribute("aria-checked", "false")
    }
  })

  it("creates a working_hours rule when a day is toggled on", async () => {
    const user = userEvent.setup()
    render(<WorkingHoursGrid />)

    await user.click(screen.getByRole("switch", { name: "Monday on" }))

    expect(mutateCreate).toHaveBeenCalledWith({
      rule_type: "working_hours",
      enforcement: "hard",
      params: { day_of_week: 0, start: "09:00", end: "17:00" },
    })
  })

  it("leaves a window scoped to one appointment type out of the general hours", async () => {
    rulesData = [
      makeRule({
        id: "intake-tue",
        params: { day_of_week: 1, start: "13:00", end: "17:00" },
        appointment_type_id: "type-intake",
      }),
    ]
    const user = userEvent.setup()
    render(<WorkingHoursGrid />)

    // Tuesday reads as off: the intake window is not the practice's hours.
    const tuesday = screen.getByRole("switch", { name: "Tuesday on" })
    expect(tuesday).toHaveAttribute("aria-checked", "false")

    // Turning Tuesday on adds general hours; it never touches the intake rule.
    await user.click(tuesday)
    expect(mutateDelete).not.toHaveBeenCalled()
    expect(mutateCreate).toHaveBeenCalledWith({
      rule_type: "working_hours",
      enforcement: "hard",
      params: { day_of_week: 1, start: "09:00", end: "17:00" },
    })
  })

  it("deletes the day's rule when toggled off", async () => {
    rulesData = [makeRule({ id: "mon", params: { day_of_week: 0, start: "09:00", end: "17:00" } })]
    const user = userEvent.setup()
    render(<WorkingHoursGrid />)

    await user.click(screen.getByRole("switch", { name: "Monday on" }))

    expect(mutateDelete).toHaveBeenCalledWith("mon")
  })

  it("seeds Monday to Friday at 9 to 5 from the empty state", async () => {
    const user = userEvent.setup()
    render(<WorkingHoursGrid />)

    await user.click(screen.getByRole("button", { name: "Set Monday to Friday, 9 to 5" }))

    expect(mutateCreate).toHaveBeenCalledTimes(5)
    for (let dayOfWeek = 0; dayOfWeek <= 4; dayOfWeek++) {
      expect(mutateCreate).toHaveBeenCalledWith({
        rule_type: "working_hours",
        enforcement: "hard",
        params: { day_of_week: dayOfWeek, start: "09:00", end: "17:00" },
      })
    }
  })

  it("shows the derived window and does not offer the seed button once a rule exists", () => {
    rulesData = [
      makeRule({ id: "mon", params: { day_of_week: 0, start: "09:00", end: "17:00" } }),
      makeRule({ id: "sat", params: { day_of_week: 5, start: "10:00", end: "14:00" } }),
    ]

    render(<WorkingHoursGrid />)

    expect(screen.getByRole("switch", { name: "Saturday on" })).toHaveAttribute("aria-checked", "true")
    const footer = screen.getByTestId("working-hours-footer")
    expect(footer).toHaveTextContent("9:00 AM")
    expect(footer).toHaveTextContent("5:00 PM")
    expect(screen.queryByRole("button", { name: "Set Monday to Friday, 9 to 5" })).not.toBeInTheDocument()
  })

  // jsdom does no layout, so the e2e availability spec measures the clipping
  // itself. This pins the cause: a fixed width sized for shorter labels.
  it("sizes each time select to its label rather than a fixed width", () => {
    rulesData = [makeRule({ params: { day_of_week: 0, start: "12:30", end: "21:30" } })]

    render(<WorkingHoursGrid />)

    for (const name of ["Monday start", "Monday end"]) {
      const trigger = screen.getByRole("combobox", { name })
      expect(trigger.className).toMatch(/\bw-fit\b/)
      expect(trigger.className).not.toMatch(/(^|\s)w-\[/)
    }
    expect(screen.getByRole("combobox", { name: "Monday start" })).toHaveTextContent("12:30 PM")
  })

  // Profile has no time zone control, so nothing here may send the clinician there.
  it("changes the time zone in place, without sending the clinician elsewhere", async () => {
    const user = userEvent.setup()
    render(<WorkingHoursGrid />)

    expect(screen.queryByRole("link", { name: /time ?zone/i })).not.toBeInTheDocument()
    const zone = screen.getByRole("combobox", { name: "Time zone" })
    expect(zone).toHaveTextContent("America/New York")

    await user.click(zone)
    await user.click(screen.getByRole("option", { name: "America/Los Angeles" }))

    expect(mutatePreferences).toHaveBeenCalledWith({ timezone: "America/Los_Angeles" })
  })

  describe("blocked time", () => {
    const weekdays = [0, 1, 2, 3, 4].map((day) =>
      makeRule({ id: `wh-${day}`, params: { day_of_week: day, start: "09:00", end: "17:00" } }),
    )
    const lunchBlock = makeRule({
      id: "lunch",
      rule_type: "block_time_range",
      params: { start: "12:00", end: "13:00" },
    })

    function segments(day: number) {
      return Array.from(
        screen.getByTestId(`working-hours-bar-${day}`).querySelectorAll("[data-testid=working-hours-segment]"),
      ).map((el) => ({
        startMin: Number(el.getAttribute("data-start-min")),
        endMin: Number(el.getAttribute("data-end-min")),
      }))
    }

    it("draws each day from the same ranges as the calendar", () => {
      rulesData = [...weekdays, lunchBlock]
      render(<WorkingHoursGrid />)

      // Monday Dec 7 2026 to Friday Dec 11, as the calendar reads them.
      for (const day of [0, 1, 2, 3, 4]) {
        expect(segments(day)).toEqual(practiceDayRanges(rulesData, `2026-12-${String(7 + day).padStart(2, "0")}`))
      }
      expect(segments(0)).toEqual([
        { startMin: 540, endMin: 720 },
        { startMin: 780, endMin: 1020 },
      ])
    })

    it("shows a weekday blocked all day as off, and keeps its hours editable", () => {
      rulesData = [...weekdays, makeRule({ id: "wed-off", rule_type: "block_day_of_week", params: { day_of_week: 2 } })]
      render(<WorkingHoursGrid />)

      expect(screen.getAllByTestId("working-hours-day-blocked")).toHaveLength(1)
      expect(screen.queryByTestId("working-hours-bar-2")).not.toBeInTheDocument()
      expect(screen.getByRole("combobox", { name: "Wednesday start" })).toHaveTextContent("9:00 AM")
      expect(segments(3)).toEqual([{ startMin: 540, endMin: 1020 }])
    })

    it("labels time kept free inside a window on the days it applies", () => {
      rulesData = [
        ...weekdays,
        makeRule({
          id: "float-lunch",
          rule_type: "floating_block",
          params: { label: "Lunch", duration_minutes: 60, window_start: "11:30", window_end: "14:00", days_of_week: [0, 1, 2, 3, 4] },
        }),
      ]
      render(<WorkingHoursGrid />)

      const label = "Lunch: 60 min free between 11:30 AM – 2:00 PM, weekdays"
      expect(screen.getAllByRole("img", { name: label })).toHaveLength(5)
      expect(screen.getByText(label)).toBeInTheDocument()
      // The time stays working time; the band only marks where it may go.
      expect(segments(0)).toEqual([{ startMin: 540, endMin: 1020 }])
    })
  })
})
