// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { FLEXIBLE_BREAK_TYPES, RuleListCard, TIME_OFF_TYPES } from "../RuleListCard"
import type { AvailabilityRule } from "@/types/availability"

const mutateCreate = vi.fn()
const mutateDelete = vi.fn()

let rulesData: AvailabilityRule[] = []

const hookUser = vi.fn()
vi.mock("@/hooks/useAvailability", () => ({
  useAvailabilityRules: (_token?: string, userId?: string | null) => {
    hookUser("list", userId)
    return { data: { data: rulesData, total: rulesData.length }, isLoading: false, error: null }
  },
  useCreateAvailabilityRule: (_token?: string, userId?: string | null) => {
    hookUser("create", userId)
    return { mutate: mutateCreate, isPending: false }
  },
  useUpdateAvailabilityRule: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteAvailabilityRule: (_token?: string, userId?: string | null) => {
    hookUser("delete", userId)
    return { mutate: mutateDelete, isPending: false }
  },
}))

function makeRule(overrides: Partial<AvailabilityRule> = {}): AvailabilityRule {
  return {
    id: "rule_1",
    user_id: "user_1",
    rule_type: "block_date_range",
    enforcement: "hard",
    params: { start_date: "2027-01-04", end_date: "2027-01-08" },
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

const LUNCH = {
  label: "Lunch",
  duration_minutes: 60,
  window_start: "11:30",
  window_end: "14:00",
  days_of_week: [0, 1, 2, 3, 4],
}

function renderCard(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

const timeOff = <RuleListCard ruleTypes={TIME_OFF_TYPES} empty="No time off yet." addLabel="Add time off" />
const breaks = (
  <RuleListCard ruleTypes={FLEXIBLE_BREAK_TYPES} empty="No flexible breaks." addLabel="Add a flexible break" />
)

describe("RuleListCard", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    rulesData = []
  })

  it("lists, adds and removes a colleague's time off for them, with no Edit", () => {
    rulesData = [makeRule()]
    renderCard(
      <RuleListCard ruleTypes={TIME_OFF_TYPES} empty="No time off yet." addLabel="Add time off" userId="ana" />
    )

    for (const hook of ["list", "create", "delete"]) expect(hookUser).toHaveBeenCalledWith(hook, "ana")
    expect(screen.getByRole("button", { name: "Remove" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull()
  })

  it("keeps Edit on the caller's own time off", () => {
    rulesData = [makeRule()]
    renderCard(timeOff)

    for (const hook of ["list", "create", "delete"]) expect(hookUser).toHaveBeenCalledWith(hook, null)
    expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument()
  })

  it("lists only its own kinds, practice-wide", () => {
    rulesData = [
      makeRule({ id: "r1" }),
      makeRule({ id: "r2", rule_type: "block_time_range", params: { start: "12:00", end: "13:00" } }),
      makeRule({ id: "r3", rule_type: "floating_block", params: LUNCH }),
      makeRule({ id: "r4", appointment_type_id: "type-1" }),
    ]

    renderCard(timeOff)

    expect(screen.getAllByText("Jan 4 – 8, 2027")).toHaveLength(1)
    expect(screen.queryByText(/Lunch/)).not.toBeInTheDocument()
    expect(screen.queryByText(/12:00/)).not.toBeInTheDocument()
  })

  it("offers only the dated kinds when adding time off", async () => {
    const user = userEvent.setup()
    renderCard(timeOff)

    expect(screen.getByText("No time off yet.")).toBeInTheDocument()
    await user.click(screen.getByRole("button", { name: "Add time off" }))
    await user.click(screen.getByRole("combobox", { name: "Away for" }))

    const options = within(screen.getByRole("listbox")).getAllByRole("option")
    expect(options.map((o) => o.textContent)).toEqual(["A stretch of days", "Single days"])
  })

  it("shows a single day off as a date, not as stored", async () => {
    const user = userEvent.setup()
    renderCard(timeOff)

    await user.click(screen.getByRole("button", { name: "Add time off" }))
    await user.click(screen.getByRole("combobox", { name: "Away for" }))
    await user.click(screen.getByRole("option", { name: "Single days" }))
    fireEvent.change(screen.getByLabelText("Dates"), { target: { value: "2027-01-21" } })
    await user.click(screen.getByRole("button", { name: "Add date" }))

    expect(screen.getByText("Thu, Jan 21, 2027")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Remove Thu, Jan 21, 2027" })).toBeInTheDocument()
    expect(screen.queryByText("2027-01-21")).not.toBeInTheDocument()
  })

  it("adds a flexible break, weekdays by default, with no type to pick", async () => {
    const user = userEvent.setup()
    renderCard(breaks)

    await user.click(screen.getByRole("button", { name: "Add a flexible break" }))
    expect(screen.queryByRole("combobox", { name: /^type$/i })).not.toBeInTheDocument()
    await user.click(screen.getByRole("button", { name: "Add a flexible break" }))

    expect(mutateCreate).toHaveBeenCalledWith(
      { rule_type: "floating_block", enforcement: "hard", params: LUNCH },
      expect.anything()
    )
  })

  it("refuses a window shorter than the time kept free", async () => {
    const user = userEvent.setup()
    renderCard(breaks)

    await user.click(screen.getByRole("button", { name: "Add a flexible break" }))
    expect(screen.getByLabelText("Not before")).toHaveValue("11:30")
    expect(screen.queryByText(/The time moves/)).toBeNull()
    const finishedBy = screen.getByLabelText("Finished by") as HTMLInputElement
    await user.clear(finishedBy)
    await user.type(finishedBy, "12:00")
    await user.click(screen.getByRole("button", { name: "Add a flexible break" }))

    expect(screen.getByText("Leave enough time between the two for the break.")).toBeInTheDocument()
    expect(mutateCreate).not.toHaveBeenCalled()
  })

  it("lists a flexible break with what it protects", () => {
    rulesData = [makeRule({ rule_type: "floating_block", params: LUNCH })]
    renderCard(breaks)

    expect(screen.getByText(/Lunch: 60 min free between .*weekdays/)).toBeInTheDocument()
  })

  it("marks the time off that can still be booked, with a warning", () => {
    rulesData = [
      makeRule({ id: "hard" }),
      makeRule({ id: "soft", enforcement: "soft", params: { start_date: "2027-02-01", end_date: "2027-02-03" } }),
    ]
    renderCard(timeOff)

    const notes = screen.getAllByText("Can be booked, with a warning")
    expect(notes).toHaveLength(1)
    expect(notes[0].closest("li")).toHaveTextContent("Feb 1 – 3, 2027")
  })

  it("confirms before removing", async () => {
    rulesData = [makeRule({ id: "r1" })]
    const user = userEvent.setup()
    window.confirm = vi.fn().mockReturnValue(false)
    renderCard(timeOff)

    await user.click(screen.getByRole("button", { name: "Remove" }))
    // Intl puts thin spaces around the range dash.
    expect(vi.mocked(window.confirm).mock.calls[0][0]?.replace(/\s/g, " ")).toBe("Remove time off for Jan 4 – 8, 2027?")
    expect(mutateDelete).not.toHaveBeenCalled()

    vi.mocked(window.confirm).mockReturnValue(true)
    await user.click(screen.getByRole("button", { name: "Remove" }))
    expect(mutateDelete).toHaveBeenCalledWith("r1", expect.anything())
  })
})
