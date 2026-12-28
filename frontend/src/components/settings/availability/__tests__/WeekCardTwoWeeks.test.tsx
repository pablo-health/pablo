// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { AvailabilityWeek, WeekBlock } from "@/types/availability"
import { WeekCard } from "../WeekCard"

const saveMutate = vi.fn()
const weekFor = vi.fn()
const saveFor = vi.fn()
let week: AvailabilityWeek

vi.mock("@/hooks/useAvailabilityWeek", () => ({
  useAvailabilityWeek: (userId: string | null) => {
    weekFor(userId)
    return { data: week, isLoading: false, error: null }
  },
  usePracticeLocations: () => ({
    data: { data: [{ id: "office-w", name: "Westside", position: 1, archived_at: null }], total: 1, choose_office: false },
  }),
  useSaveAvailabilityWeek: (userId: string | null) => {
    saveFor(userId)
    return { mutate: saveMutate, isPending: false }
  },
}))

vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => ({ data: { timezone: "America/New_York" } }),
  useUpdatePreferences: () => ({ mutate: vi.fn(), isPending: false }),
}))

const MONDAY: WeekBlock = {
  day_of_week: 0,
  start: "09:00",
  end: "12:00",
  place: "office",
  location_id: "office-w",
  video_from_office: true,
  enforcement: "hard",
}

function makeWeek(extra: Partial<AvailabilityWeek> = {}): AvailabilityWeek {
  return {
    user_id: "user-1",
    name: "Sam Rivera",
    timezone: "America/New_York",
    can_edit: true,
    repeats: "every_week",
    week_a_start: null,
    blocks: [MONDAY],
    bands: [],
    ...extra,
  }
}

const repeats = () => screen.getByRole("radiogroup", { name: "Repeats" })
const blockStarts = () => screen.queryAllByTestId("painted-block").map((b) => b.getAttribute("data-start"))
const saved = () => saveMutate.mock.calls[0][0]

describe("WeekCard on a two-week pattern", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // Wednesday 2027-01-06: turning the pattern on starts Week A on that week's Monday.
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date(2027, 0, 6, 10, 0))
    week = makeWeek()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it("turning it on copies the week into Week A and Week B and saves both", async () => {
    const user = userEvent.setup()
    render(<WeekCard />)

    await user.click(within(repeats()).getByRole("radio", { name: "Two-week pattern" }))
    expect(screen.getByRole("tab", { name: "Week A" })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByTestId("week-a-starts")).toHaveTextContent("Week A starts Mon Jan 4.")
    await user.click(screen.getByRole("tab", { name: "Week B" }))
    expect(blockStarts()).toEqual(["09:00"])

    await user.click(screen.getByRole("button", { name: "Save week" }))
    expect(saved()).toEqual({
      repeats: "two_weeks",
      week_a_start: "2027-01-04",
      blocks: [
        { ...MONDAY, week: "a" },
        { ...MONDAY, week: "b" },
      ],
    })
  })

  it("paints only the week on show", async () => {
    week = makeWeek({
      repeats: "two_weeks",
      week_a_start: "2027-01-04",
      blocks: [{ ...MONDAY, week: "a" }, { ...MONDAY, start: "13:00", end: "17:00", week: "b" }],
    })
    const user = userEvent.setup()
    render(<WeekCard />)
    expect(blockStarts()).toEqual(["09:00"])

    await user.click(screen.getByRole("tab", { name: "Week B" }))
    expect(blockStarts()).toEqual(["13:00"])
    fireEvent.pointerDown(screen.getByTestId(`cell-1-${8 * 60}`))
    fireEvent.pointerUp(window)
    await user.click(screen.getByRole("button", { name: "Save week" }))

    const blocks = saved().blocks as WeekBlock[]
    expect(blocks.filter((b) => b.week === "a")).toEqual([{ ...MONDAY, week: "a" }])
    expect(blocks.filter((b) => b.week === "b").map((b) => `${b.day_of_week} ${b.start}`)).toEqual(["0 13:00", "1 08:00"])
  })

  it("asks before turning it off, then keeps Week A as every week", async () => {
    week = makeWeek({
      repeats: "two_weeks",
      week_a_start: "2027-01-04",
      blocks: [{ ...MONDAY, week: "a" }, { ...MONDAY, start: "13:00", end: "17:00", week: "b" }],
    })
    const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
    window.confirm = confirm
    const user = userEvent.setup()
    render(<WeekCard />)

    await user.click(within(repeats()).getByRole("radio", { name: "Every week" }))
    expect(confirm).toHaveBeenCalledWith("Keep Week A and remove Week B?")
    expect(screen.getByRole("tab", { name: "Week B" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Save week" })).toBeNull()

    await user.click(within(repeats()).getByRole("radio", { name: "Every week" }))
    expect(screen.queryByRole("tab", { name: "Week B" })).toBeNull()
    await user.click(screen.getByRole("button", { name: "Save week" }))
    expect(saved()).toEqual({ repeats: "every_week", week_a_start: null, blocks: [{ ...MONDAY, week: null }] })
  })

  it("names a missing start date on Save and sends nothing", async () => {
    const user = userEvent.setup()
    render(<WeekCard />)

    await user.click(within(repeats()).getByRole("radio", { name: "Two-week pattern" }))
    fireEvent.change(screen.getByLabelText("Week A starts"), { target: { value: "" } })
    await user.click(screen.getByRole("button", { name: "Save week" }))

    expect(screen.getByRole("alert")).toHaveTextContent("Week A starts: pick a date.")
    expect(saveMutate).not.toHaveBeenCalled()
  })

  it("moves the pattern's start when another date is picked", async () => {
    week = makeWeek({ repeats: "two_weeks", week_a_start: "2027-01-04", blocks: [{ ...MONDAY, week: "a" }] })
    const user = userEvent.setup()
    render(<WeekCard />)

    fireEvent.change(screen.getByLabelText("Week A starts"), { target: { value: "2027-01-13" } })
    expect(screen.getByTestId("week-a-starts")).toHaveTextContent("Week A starts Mon Jan 11.")
    await user.click(screen.getByRole("button", { name: "Save week" }))
    expect(saved().week_a_start).toBe("2027-01-13")
  })
})

describe("WeekCard for a colleague", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    week = makeWeek({ user_id: "user-2", name: "Ana Diaz", timezone: "America/Los_Angeles" })
  })

  it("reads and saves the colleague's week and names their time zone", async () => {
    const user = userEvent.setup()
    render(<WeekCard userId="user-2" />)

    expect(weekFor).toHaveBeenCalledWith("user-2")
    expect(saveFor).toHaveBeenCalledWith("user-2")
    expect(screen.getByText("Times are in America/Los Angeles.")).toBeInTheDocument()
    expect(screen.queryByLabelText("Time zone")).toBeNull()

    fireEvent.pointerDown(screen.getByTestId(`cell-1-${9 * 60}`))
    fireEvent.pointerUp(window)
    await user.click(screen.getByRole("button", { name: "Save week" }))
    expect(saveMutate).toHaveBeenCalledTimes(1)
  })

  it("keeps the caller's own time zone picker on their own week", () => {
    week = makeWeek()
    render(<WeekCard />)

    expect(weekFor).toHaveBeenCalledWith(null)
    expect(screen.getByLabelText("Time zone")).toBeInTheDocument()
    expect(screen.queryByText(/^Times are in/)).toBeNull()
  })
})
