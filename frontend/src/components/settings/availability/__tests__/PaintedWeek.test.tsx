// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { AvailabilityWeek, PracticeLocationList, WeekBlock } from "@/types/availability"
import { ApiError } from "@/lib/api/client"
import { WeekCard } from "../WeekCard"

const saveMutate = vi.fn()
let week: AvailabilityWeek
let offices: PracticeLocationList

vi.mock("@/hooks/useAvailabilityWeek", () => ({
  useAvailabilityWeek: () => ({ data: week, isLoading: false, error: null }),
  usePracticeLocations: () => ({ data: offices }),
  useSaveAvailabilityWeek: () => ({ mutate: saveMutate, isPending: false }),
}))

let peopleTerm: "clients" | "patients" = "clients"
vi.mock("@/hooks/usePeopleTerm", async () => {
  const { sessionWords } = await import("@/lib/peopleTerm")
  return { useSessionWords: () => sessionWords(peopleTerm) }
})

vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => ({ data: { timezone: "America/New_York" } }),
  useUpdatePreferences: () => ({ mutate: vi.fn(), isPending: false }),
}))

const WESTSIDE = { id: "office-w", name: "Westside", position: 1, archived_at: null }
const MIDTOWN = { id: "office-m", name: "Midtown", position: 2, archived_at: null }
const UPTOWN = { id: "office-u", name: "Uptown", position: 3, archived_at: "2026-12-01T00:00:00Z" }

function block(day: number, start: string, end: string, locationId: string | null): WeekBlock {
  return locationId
    ? { day_of_week: day, start, end, place: "office", location_id: locationId, video_from_office: true, enforcement: "hard" }
    : { day_of_week: day, start, end, place: "video", enforcement: "hard" }
}

function makeWeek(blocks: WeekBlock[], extra: Partial<AvailabilityWeek> = {}): AvailabilityWeek {
  return {
    user_id: "user-1",
    name: "Sam Rivera",
    timezone: "America/New_York",
    can_edit: true,
    repeats: "every_week",
    week_a_start: null,
    blocks,
    bands: [],
    ...extra,
  }
}

/** Drag from one half-hour cell to another and let go. */
function drag(fromDay: number, fromMinute: number, toDay: number, toMinute: number) {
  fireEvent.pointerDown(screen.getByTestId(`cell-${fromDay}-${fromMinute}`))
  fireEvent.pointerEnter(screen.getByTestId(`cell-${toDay}-${toMinute}`))
  fireEvent.pointerUp(window)
}

const unsaved = () => screen.queryByText("You have changes that aren't saved.")
const paletteNames = () =>
  within(screen.getByRole("radiogroup", { name: "Paint with" }))
    .getAllByRole("radio")
    .map((r) => r.textContent)

describe("WeekCard", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    peopleTerm = "clients"
    offices = { data: [WESTSIDE, MIDTOWN, UPTOWN], total: 3, choose_office: true }
    week = makeWeek([block(0, "09:00", "12:00", "office-w"), block(2, "08:15", "11:45", null)])
  })

  it("paints with each open office, Video and Erase; a closed office's block stays, marked", () => {
    week = makeWeek([block(1, "09:00", "12:00", "office-u")])
    render(<WeekCard />)

    expect(paletteNames()).toEqual(["Westside", "Midtown", "Video", "Erase"])
    expect(screen.getAllByTestId("painted-block")[0]).toHaveTextContent("Uptown (closed)")
    expect(screen.getByTestId("day-line-1")).toHaveTextContent(
      "Tuesday: 9:00 AM – 12:00 PM Uptown (closed) · Office closed: video only",
    )
  })

  it("says a closed office's hours aren't offered when they take no video", () => {
    week = makeWeek([
      { ...block(1, "09:00", "10:00", "office-u"), video_from_office: false },
      { ...block(1, "11:00", "12:00", "office-u"), video_from_office: false },
    ])
    render(<WeekCard />)

    const line = screen.getByTestId("day-line-1")
    expect(line).toHaveTextContent(
      "Tuesday: 9:00 AM – 10:00 AM Uptown (closed), 11:00 AM – 12:00 PM Uptown (closed) · Office closed: not offered",
    )
    expect(within(line).getAllByText(/Office closed/)).toHaveLength(1)
  })

  it("offers In office, Video and Erase with one office open", () => {
    offices = { data: [WESTSIDE], total: 1, choose_office: false }
    render(<WeekCard />)

    expect(paletteNames()).toEqual(["In office", "Video", "Erase"])
  })

  it("shows a week loaded from old rules with no save prompt", () => {
    render(<WeekCard />)

    expect(screen.getAllByTestId("painted-block")).toHaveLength(2)
    expect(unsaved()).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Save week" })).not.toBeInTheDocument()
  })

  it("sends nothing until Save week, then the whole week", async () => {
    const user = userEvent.setup()
    render(<WeekCard />)

    await user.click(screen.getByRole("radio", { name: "Midtown" }))
    drag(0, 13 * 60, 0, 16 * 60 + 30)

    expect(saveMutate).not.toHaveBeenCalled()
    expect(unsaved()).toBeInTheDocument()
    expect(screen.getByTestId("day-line-0")).toHaveTextContent(
      "Monday: 9:00 AM – 12:00 PM Westside, 1:00 PM – 5:00 PM Midtown",
    )

    await user.click(screen.getByRole("button", { name: "Save week" }))

    expect(saveMutate).toHaveBeenCalledTimes(1)
    expect(saveMutate.mock.calls[0][0]).toEqual({
      repeats: "every_week",
      week_a_start: null,
      blocks: [
        block(0, "09:00", "12:00", "office-w"),
        block(0, "13:00", "17:00", "office-m"),
        block(2, "08:15", "11:45", null),
      ],
    })
  })

  it("puts the loaded week back on Discard", async () => {
    const user = userEvent.setup()
    render(<WeekCard />)

    await user.click(screen.getByRole("radio", { name: "Erase" }))
    drag(0, 9 * 60, 0, 11 * 60 + 30)
    expect(screen.getByTestId("day-line-0")).toHaveTextContent("Monday: off")

    await user.click(screen.getByRole("button", { name: "Discard" }))

    expect(screen.getByTestId("day-line-0")).toHaveTextContent("Monday: 9:00 AM – 12:00 PM Westside")
    expect(unsaved()).not.toBeInTheDocument()
  })

  it("shows the server's sentence when a save is refused", async () => {
    saveMutate.mockImplementation((_body, { onError }) =>
      onError(new ApiError("OFFICE_CLOSED", "That office is closed. Choose another one.")),
    )
    const user = userEvent.setup()
    render(<WeekCard />)

    drag(4, 9 * 60, 4, 9 * 60)
    await user.click(screen.getByRole("button", { name: "Save week" }))

    expect(screen.getByRole("alert")).toHaveTextContent("That office is closed. Choose another one.")
  })

  it("adds, changes and removes hours in the day editor by keyboard", async () => {
    const user = userEvent.setup()
    week = makeWeek([])
    render(<WeekCard />)

    screen.getByRole("button", { name: "Edit Tuesday" }).focus()
    await user.keyboard("{Enter}")
    screen.getByRole("button", { name: "Add hours" }).focus()
    await user.keyboard("{Enter}")
    expect(screen.getByTestId("day-line-1")).toHaveTextContent("Tuesday: 9:00 AM – 5:00 PM Westside")

    const end = screen.getByLabelText("Tuesday hours 1 end")
    await user.clear(end)
    await user.type(end, "15:45")
    await user.selectOptions(screen.getByLabelText("Tuesday hours 1 place"), "Video")
    expect(screen.getByTestId("day-line-1")).toHaveTextContent("Tuesday: 9:00 AM – 3:45 PM Video")

    screen.getByRole("button", { name: "Remove Tuesday hours 1" }).focus()
    await user.keyboard("{Enter}")
    expect(screen.getByTestId("day-line-1")).toHaveTextContent("Tuesday: off")
  })

  it("names a day whose hours end before they start when Save week is pressed", async () => {
    const user = userEvent.setup()
    render(<WeekCard />)

    await user.click(screen.getByRole("button", { name: "Edit Monday" }))
    const end = screen.getByLabelText("Monday hours 1 end")
    await user.clear(end)
    await user.type(end, "08:00")
    await user.click(screen.getByRole("button", { name: "Save week" }))

    expect(screen.getByRole("alert")).toHaveTextContent("Monday: the end time has to be after the start.")
    expect(saveMutate).not.toHaveBeenCalled()
  })

  it("draws a flexible break over its days only, with its label, and the hours under it still paint", async () => {
    week = makeWeek([block(0, "09:00", "17:00", "office-w")], {
      bands: [
        {
          rule_id: "band-1",
          label: "Lunch",
          duration_minutes: 30,
          window_start: "11:00",
          window_end: "13:00",
          days_of_week: [0, 2],
        },
      ],
    })
    const user = userEvent.setup()
    render(<WeekCard />)

    const bands = screen.getAllByTestId("painted-band")
    expect(bands).toHaveLength(2)
    expect(within(screen.getByTestId("painted-day-0")).getByTestId("painted-band")).toHaveTextContent("Lunch, 30 min")
    expect(within(screen.getByTestId("painted-day-1")).queryByTestId("painted-band")).not.toBeInTheDocument()
    expect(within(bands[0]).getByText("Lunch, 30 min")).toHaveAttribute(
      "title",
      expect.stringMatching(/^Lunch: 30 min free between/),
    )

    await user.click(screen.getByRole("radio", { name: "Erase" }))
    drag(0, 11 * 60 + 30, 0, 11 * 60 + 30)
    expect(screen.getByTestId("day-line-0")).toHaveTextContent(
      "Monday: 9:00 AM – 11:30 AM Westside, 12:00 PM – 5:00 PM Westside",
    )
  })

  describe("on a two-week week, the office video question is about Week A only", () => {
    const weekA = (video: boolean) => ({ ...block(0, "09:00", "12:00", "office-w"), video_from_office: video, week: "a" as const })
    const weekB = { ...block(1, "09:00", "12:00", "office-m"), video_from_office: false, week: "b" as const }
    const twoWeeks = (a: WeekBlock) => makeWeek([a, weekB], { repeats: "two_weeks", week_a_start: "2026-12-07" })
    const question = () => screen.getByRole("radiogroup", { name: "Take video sessions during office hours?" })

    it("reads the answer from Week A's blocks", () => {
      week = twoWeeks(weekA(true))
      render(<WeekCard />)

      expect(within(question()).getByRole("radio", { name: "Yes" })).toHaveAttribute("aria-checked", "true")
    })

    it("sets Week A's blocks and sends Week B back as it was", async () => {
      week = twoWeeks(weekA(false))
      const user = userEvent.setup()
      render(<WeekCard />)

      await user.click(within(question()).getByRole("radio", { name: "Yes" }))
      await user.click(screen.getByRole("button", { name: "Save week" }))

      expect(saveMutate.mock.calls[0][0].blocks).toEqual([weekA(true), weekB])
    })
  })

  it("asks the office video question in the practice's word", () => {
    peopleTerm = "patients"
    render(<WeekCard />)

    expect(screen.getByRole("radiogroup", { name: "Take video appointments during office hours?" })).toBeInTheDocument()
  })

  it("offers to set Monday to Friday 9 to 5 on an empty week", async () => {
    week = makeWeek([])
    const user = userEvent.setup()
    render(<WeekCard />)

    expect(screen.getByText("No hours yet.")).toBeInTheDocument()
    await user.click(screen.getByRole("button", { name: "Set Monday to Friday, 9 to 5" }))

    expect(screen.getByTestId("day-line-4")).toHaveTextContent("Friday: 9:00 AM – 5:00 PM Westside")
    expect(screen.getByTestId("day-line-5")).toHaveTextContent("Saturday: off")
    expect(unsaved()).toBeInTheDocument()
  })
})
