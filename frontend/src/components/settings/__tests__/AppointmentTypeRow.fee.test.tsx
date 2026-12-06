// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The fee and length fields keep every keystroke and save once, on blur or
 * Enter. Most tests never re-render the parent, the way the page looks between
 * a save and its refetch; the last block moves the saved value underneath.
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
  const row = (type: AppointmentTypeResponse) => (
    <ul>
      <AppointmentTypeRow
        appointmentType={type}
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
  const { rerender } = render(row(makeType(overrides)))
  return {
    onChange,
    savedAs: (next: Partial<AppointmentTypeResponse>) => rerender(row(makeType({ ...overrides, ...next }))),
    fee: screen.getByLabelText(/^fee/i),
    length: screen.getByLabelText(/^length/i),
    code: screen.getByLabelText(/^service code/i),
  }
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

  it("writes nothing when the field is only tabbed through", async () => {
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

describe("when the saved value changes underneath the row", () => {
  it("shows the new fee, and tabbing through writes nothing back", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee, savedAs } = renderRow({ default_fee_cents: 16000 })

    savedAs({ default_fee_cents: 17500 })
    expect(fee).toHaveValue(175)
    await user.click(fee)
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
  })

  it("shows the new length, and tabbing through writes nothing back", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, length, savedAs } = renderRow({ duration_minutes: 50 })

    savedAs({ duration_minutes: 60 })
    expect(length).toHaveValue(60)
    await user.click(length)
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
  })

  it("shows the new service code, and tabbing through writes nothing back", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, code, savedAs } = renderRow({ cpt: "90837" })

    savedAs({ cpt: "90834" })
    expect(code).toHaveValue("90834")
    await user.click(code)
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
  })

  it("shows the new fee after an earlier tab-through, and writes nothing back", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee, savedAs } = renderRow({ default_fee_cents: 16000 })

    await user.click(fee)
    await user.tab()
    savedAs({ default_fee_cents: 17500 })
    expect(fee).toHaveValue(175)
    await user.click(fee)
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
  })

  it("shows the new length after an earlier tab-through, and writes nothing back", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, length, savedAs } = renderRow({ duration_minutes: 50 })

    await user.click(length)
    await user.tab()
    savedAs({ duration_minutes: 60 })
    expect(length).toHaveValue(60)
    await user.click(length)
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
  })

  it("keeps a fee being typed when the saved one arrives", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee, savedAs } = renderRow({ default_fee_cents: 16000 })

    await user.clear(fee)
    await user.type(fee, "18")
    savedAs({ default_fee_cents: 17500 })
    expect(fee).toHaveValue(18)
    await user.type(fee, "0")
    await user.tab()

    expect(onChange).toHaveBeenCalledWith({ default_fee_cents: 18000 })
  })

  it("sends a correction made before the first save's refetch lands", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee } = renderRow({ default_fee_cents: 16000 })

    await user.clear(fee)
    await user.type(fee, "175{Enter}")
    await user.clear(fee)
    await user.type(fee, "160{Enter}")

    expect(onChange.mock.calls).toEqual([[{ default_fee_cents: 17500 }], [{ default_fee_cents: 16000 }]])
  })

  it("puts back the fee just saved, not the stale one, when the text is not a fee", async () => {
    const user = userEvent.setup({ delay: null })
    const { onChange, fee } = renderRow({ default_fee_cents: 16000 })

    await user.clear(fee)
    await user.type(fee, "175{Enter}")
    await user.clear(fee)
    await user.type(fee, "-5{Enter}")

    expect(onChange.mock.calls).toEqual([[{ default_fee_cents: 17500 }]])
    expect(fee).toHaveValue(175)
  })
})
