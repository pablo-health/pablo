// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { AvailabilityPage } from "../AvailabilityPage"

let isAdmin = true
const cliniciansEnabled = vi.fn()

vi.mock("../../useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({ data: { is_practice_admin: isAdmin } }),
}))

vi.mock("@/hooks/useAvailabilityWeek", () => ({
  useAvailabilityWeek: () => ({ data: { user_id: "me" } }),
  useWeekClinicians: (enabled: boolean) => {
    cliniciansEnabled(enabled)
    return {
      data: enabled
        ? {
            data: [
              { user_id: "me", name: "Sam Rivera" },
              { user_id: "ana", name: "Ana Diaz" },
            ],
          }
        : undefined,
    }
  },
}))

// The cards have their own tests; here they only show whose week they were given.
vi.mock("../../availability/WeekCard", () => ({
  WeekCard: ({ userId }: { userId: string | null }) => <p>{`week of ${userId ?? "mine"}`}</p>,
}))
vi.mock("../../availability/RuleListCard", () => ({
  TIME_OFF_TYPES: ["block_date_range", "block_specific_dates"],
  RuleListCard: ({ userId }: { userId: string | null }) => <p>{`time off of ${userId ?? "mine"}`}</p>,
}))
vi.mock("../../availability/MoreOptions", () => ({ MoreOptions: () => <p>more options</p> }))
vi.mock("../../settingsSlots.extensions", () => ({ AvailabilityExtras: () => <p>extras</p> }))

describe("AvailabilityPage", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    isAdmin = true
  })

  it("shows an admin whose week it is, their own first", () => {
    render(<AvailabilityPage />)

    expect(screen.getByRole("combobox", { name: "Whose week" })).toHaveTextContent("Mine")
    expect(screen.getByText("Your week")).toBeInTheDocument()
    expect(screen.getByText("week of mine")).toBeInTheDocument()
    expect(screen.getByText("time off of mine")).toBeInTheDocument()
    expect(screen.getByText("more options")).toBeInTheDocument()
    expect(screen.getByText("extras")).toBeInTheDocument()
  })

  it("gives a clinician who is not an admin no menu and asks for no list", () => {
    isAdmin = false
    render(<AvailabilityPage />)

    expect(screen.queryByRole("combobox", { name: "Whose week" })).toBeNull()
    expect(cliniciansEnabled).toHaveBeenCalledWith(false)
    expect(screen.getByText("Your week")).toBeInTheDocument()
  })

  it("opens a colleague's week and time off, and hides what stays their own", async () => {
    const user = userEvent.setup()
    render(<AvailabilityPage />)

    await user.click(screen.getByRole("combobox", { name: "Whose week" }))
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["Mine", "Ana Diaz"])
    await user.click(screen.getByRole("option", { name: "Ana Diaz" }))

    expect(screen.getByText("Ana Diaz's week")).toBeInTheDocument()
    expect(screen.getByText("week of ana")).toBeInTheDocument()
    expect(screen.getByText("Dates Ana Diaz is away.")).toBeInTheDocument()
    expect(screen.getByText("time off of ana")).toBeInTheDocument()
    expect(screen.queryByText("more options")).toBeNull()
    expect(screen.queryByText("extras")).toBeNull()

    await user.click(screen.getByRole("combobox", { name: "Whose week" }))
    await user.click(screen.getByRole("option", { name: "Mine" }))
    expect(screen.getByText("Your week")).toBeInTheDocument()
    expect(screen.getByText("more options")).toBeInTheDocument()
  })
})
