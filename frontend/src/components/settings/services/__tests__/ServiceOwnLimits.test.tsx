// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A service's other rules (a weekly cap, a buffer, blocked dates) are listed on
 * it, each with Remove. Its hours and closed days are "When it's offered".
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { ServiceOwnLimits } from "../ServiceOwnLimits"
import type { AvailabilityRule } from "@/types/availability"

const mutateDelete = vi.fn()
let rulesData: AvailabilityRule[] = []

vi.mock("@/hooks/useAvailability", () => ({
  useAvailabilityRules: () => ({ data: { data: rulesData, total: rulesData.length } }),
  useDeleteAvailabilityRule: () => ({ mutate: mutateDelete, isPending: false }),
}))

function rule(overrides: Partial<AvailabilityRule>): AvailabilityRule {
  return {
    id: "r",
    user_id: "u",
    rule_type: "max_per_week",
    enforcement: "hard",
    params: { max: 2 },
    appointment_type_id: "type-intake",
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

const intakeWeekly = rule({ id: "intake-weekly" })
const intakeWednesdays = rule({
  id: "intake-wed",
  rule_type: "working_hours",
  params: { day_of_week: 2, start: "09:00", end: "12:00" },
  allow_other_types: false,
})
const intakeFridaysOff = rule({ id: "intake-fri", rule_type: "block_day_of_week", params: { day_of_week: 4 } })
const generalWeekly = rule({ id: "weekly", params: { max: 20 }, appointment_type_id: null })
const followUpWeekly = rule({ id: "follow-up-weekly", params: { max: 5 }, appointment_type_id: "type-follow-up" })

describe("Your limits for this service", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    rulesData = [intakeWeekly, intakeWednesdays, intakeFridaysOff, generalWeekly, followUpWeekly]
  })

  it("lists the service's weekly cap as one line, and Remove deletes that rule only", async () => {
    const user = userEvent.setup()
    render(<ServiceOwnLimits appointmentTypeId="type-intake" />)

    expect(screen.getByText("Your limits for this service")).toBeInTheDocument()
    expect(screen.getAllByRole("listitem")).toHaveLength(1)
    expect(screen.getByRole("listitem")).toHaveTextContent("Max 2 appointments per week")

    await user.click(screen.getByRole("button", { name: "Remove" }))
    expect(mutateDelete).toHaveBeenCalledTimes(1)
    expect(mutateDelete.mock.calls[0][0]).toBe("intake-weekly")
  })

  it("is absent when the service has no limits of its own", () => {
    rulesData = [intakeWednesdays, intakeFridaysOff, generalWeekly, followUpWeekly]
    const { container } = render(<ServiceOwnLimits appointmentTypeId="type-intake" />)
    expect(container).toBeEmptyDOMElement()
  })
})
