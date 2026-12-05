// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The fee and length fields keep every keystroke and save once, on blur or
 * Enter. The parent here never re-renders with a new value, the way the page
 * looks between a save and its refetch.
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
    min_notice_hours: null,
    earliest_offer_business_days: 1,
    horizon: 10,
    horizon_unit: "business",
    self_bookable: false,
    offerable: true,
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

function renderRow(overrides: Partial<AppointmentTypeResponse> = {}) {
  const onChange = vi.fn()
  render(
    <ul>
      <AppointmentTypeRow
        appointmentType={makeType(overrides)}
        open
        onToggle={vi.fn()}
        onChange={onChange}
        onDelete={vi.fn()}
        showSelfBook={false}
        showOffering={false}
        defaultNoticeHours={24}
      />
    </ul>
  )
  return { onChange, fee: screen.getByLabelText(/^fee/i), length: screen.getByLabelText(/^length/i) }
}

describe("the fee field", () => {
  it("keeps every digit typed quickly and saves once, on blur", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee } = renderRow()

    await user.type(fee, "1750")
    expect(fee).toHaveValue(1750)
    expect(onChange).not.toHaveBeenCalled()

    await user.tab()
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith({ default_fee_cents: 175000 })
  })

  it("saves on Enter", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee } = renderRow({ default_fee_cents: 16000 })

    await user.clear(fee)
    await user.type(fee, "175.50{Enter}")

    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith({ default_fee_cents: 17550 })
  })

  it("writes nothing when she only tabs through", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee } = renderRow({ default_fee_cents: 16000 })

    await user.click(fee)
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
  })

  it("keeps an emptied fee unset, distinct from free", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee } = renderRow({ default_fee_cents: 16000 })

    await user.clear(fee)
    await user.tab()
    expect(onChange).toHaveBeenLastCalledWith({ default_fee_cents: null })

    await user.type(fee, "0")
    await user.tab()
    expect(onChange).toHaveBeenLastCalledWith({ default_fee_cents: 0 })
  })
})

describe("the length field", () => {
  it("keeps every digit typed quickly and saves once, on blur", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, length } = renderRow()

    await user.clear(length)
    await user.type(length, "120")
    expect(length).toHaveValue(120)

    await user.tab()
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith({ duration_minutes: 120 })
  })

  it("puts the saved length back instead of saving one out of range", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, length } = renderRow()

    await user.clear(length)
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
    expect(length).toHaveValue(50)
  })
})
