// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The booking window is two controls: as soon as (hours, days or weeks, or
 * the practice default) and as far ahead (days, weeks or months). They store
 * hours and calendar days, and show the largest unit that divides evenly.
 */

import { describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { AppointmentTypeRow } from "../AppointmentTypeRow"
import type { AppointmentTypeResponse } from "@/types/scheduling"

function makeType(overrides: Partial<AppointmentTypeResponse> = {}): AppointmentTypeResponse {
  return {
    id: "type_session",
    user_id: "user_1",
    name: "Session",
    default_fee_cents: null,
    duration_minutes: 50,
    cpt: null,
    audience: "existing",
    min_notice_hours: 24,
    earliest_offer_business_days: 0,
    horizon: 10,
    horizon_unit: "days",
    self_bookable: false,
    offerable: true,
    where_offered: "either",
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

function renderRow(overrides: Partial<AppointmentTypeResponse> = {}) {
  const onChange = vi.fn().mockResolvedValue(true)
  const row = (type: AppointmentTypeResponse) => (
    <ul>
      <AppointmentTypeRow
        appointmentType={type}
        open
        onToggle={vi.fn()}
        onChange={onChange}
        onDelete={vi.fn()}
        showSelfBook={false}
        showOffering
        defaultNoticeHours={24}
      />
    </ul>
  )
  const { rerender } = render(row(makeType(overrides)))
  return {
    onChange,
    savedAs: (next: Partial<AppointmentTypeResponse>) => rerender(row(makeType({ ...overrides, ...next }))),
  }
}

const soonNumber = () => screen.getByRole("spinbutton", { name: "As soon as: number" })
const soonUnit = () => screen.getByRole("combobox", { name: "As soon as: unit" })
const aheadNumber = () => screen.getByRole("spinbutton", { name: "As far ahead as: number" })
const aheadUnit = () => screen.getByRole("combobox", { name: "As far ahead as: unit" })

describe("the booking window", () => {
  it("saves 4 hours and 2 months as hours and calendar days, and shows them back", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, savedAs } = renderRow()

    await user.click(soonUnit())
    await user.click(screen.getByRole("option", { name: "hour" }))
    expect(onChange).toHaveBeenLastCalledWith({ min_notice_hours: 1 })
    await user.clear(soonNumber())
    await user.type(soonNumber(), "4")
    await user.tab()
    expect(onChange).toHaveBeenLastCalledWith({ min_notice_hours: 4 })

    await user.clear(aheadNumber())
    await user.type(aheadNumber(), "2")
    await user.click(aheadUnit())
    await user.click(screen.getByRole("option", { name: "months" }))
    expect(onChange).toHaveBeenLastCalledWith({ horizon: 60, horizon_unit: "days" })

    savedAs({ min_notice_hours: 4, horizon: 60 })
    expect(soonNumber()).toHaveValue(4)
    expect(soonUnit()).toHaveTextContent("hours")
    expect(aheadNumber()).toHaveValue(2)
    expect(aheadUnit()).toHaveTextContent("months")
    expect(screen.getByTestId("appointment-type-offering")).toHaveTextContent("Bookable from 4 hours to 2 months ahead")
  })

  it("shows the largest unit that divides evenly", () => {
    renderRow({ min_notice_hours: 336, horizon: 14 })

    expect(soonNumber()).toHaveValue(2)
    expect(soonUnit()).toHaveTextContent("weeks")
    expect(aheadNumber()).toHaveValue(2)
    expect(aheadUnit()).toHaveTextContent("weeks")
  })

  it("can follow the practice default again", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, savedAs } = renderRow({ min_notice_hours: 48 })

    await user.click(soonUnit())
    await user.click(screen.getByRole("option", { name: "Practice default (1 day)" }))
    expect(onChange).toHaveBeenLastCalledWith({ min_notice_hours: null })

    savedAs({ min_notice_hours: null })
    expect(screen.queryByRole("spinbutton", { name: "As soon as: number" })).not.toBeInTheDocument()
    expect(screen.getByTestId("appointment-type-offering")).toHaveTextContent("Bookable from 1 day (default)")
  })

  it("offers no business days and no earliest-day setting", async () => {
    const user = userEvent.setup({ delay: null })
    renderRow()

    await user.click(aheadUnit())
    const units = screen.getAllByRole("option").map((o) => o.textContent)
    expect(units).toEqual(["days", "weeks", "months"])
    expect(screen.queryByText(/business/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/earliest/i)).not.toBeInTheDocument()
  })

  it("keeps the saved value when the typed one is not a number of days", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange } = renderRow()

    await user.clear(aheadNumber())
    await user.type(aheadNumber(), "0")
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
    expect(aheadNumber()).toHaveValue(10)
  })

  it("keeps the saved value past a year of notice or two years ahead", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange } = renderRow({ min_notice_hours: 336, horizon: 60 })

    await user.clear(soonNumber())
    await user.type(soonNumber(), "53")
    await user.tab()
    await user.clear(aheadNumber())
    await user.type(aheadNumber(), "25")
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
    expect(soonNumber()).toHaveValue(2)
    expect(soonNumber()).toHaveAttribute("max", "52")
    expect(aheadNumber()).toHaveValue(2)
    expect(aheadNumber()).toHaveAttribute("max", "24")
  })

  it("caps the number at the new unit's limit when the unit changes", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange } = renderRow({ horizon: 50 })

    await user.click(aheadUnit())
    await user.click(screen.getByRole("option", { name: "months" }))

    expect(onChange).toHaveBeenLastCalledWith({ horizon: 720, horizon_unit: "days" })
  })
})
