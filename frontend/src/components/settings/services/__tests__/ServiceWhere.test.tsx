// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it, vi } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { AppointmentTypeRow } from "../../AppointmentTypeRow"
import type { AppointmentTypeResponse, WhereOffered } from "@/types/scheduling"

function makeType(where: WhereOffered): AppointmentTypeResponse {
  return {
    id: "type_intake",
    user_id: "user_1",
    name: "Intake",
    default_fee_cents: null,
    duration_minutes: 60,
    cpt: null,
    audience: "new",
    min_notice_hours: null,
    earliest_offer_business_days: 1,
    horizon: 10,
    horizon_unit: "days",
    self_bookable: false,
    offerable: true,
    where_offered: where,
    created_at: null,
    updated_at: null,
  }
}

function renderRow(where: WhereOffered, onChange: (patch: object) => Promise<boolean>) {
  render(
    <ul>
      <AppointmentTypeRow
        appointmentType={makeType(where)}
        open
        onToggle={vi.fn()}
        onChange={onChange}
        onDelete={vi.fn()}
        showSelfBook={false}
        showOffering
        defaultNoticeHours={24}
      />
    </ul>,
  )
  return screen.getByRole("radiogroup", { name: "Where it happens" })
}

function checked(group: HTMLElement): string | null {
  return group.querySelector('[aria-checked="true"]')?.textContent ?? null
}

describe("Where it happens", () => {
  it.each([
    ["in_person", "In person"],
    ["video", "Video"],
    ["either", "Either"],
  ] as const)("shows the saved %s as %s", (where, label) => {
    const group = renderRow(where, vi.fn().mockResolvedValue(true))
    expect(checked(group)).toBe(label)
  })

  it("sends only where_offered when Video is chosen", async () => {
    const onChange = vi.fn().mockResolvedValue(true)
    const group = renderRow("either", onChange)

    await userEvent.click(screen.getByRole("radio", { name: "Video" }))

    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith({ where_offered: "video" })
    expect(checked(group)).toBe("Video")
  })

  it("sends nothing when the saved choice is clicked again", async () => {
    const onChange = vi.fn().mockResolvedValue(true)
    renderRow("in_person", onChange)

    await userEvent.click(screen.getByRole("radio", { name: "In person" }))

    expect(onChange).not.toHaveBeenCalled()
  })

  it("shows the saved choice again when the save fails", async () => {
    const group = renderRow("in_person", vi.fn().mockResolvedValue(false))

    await userEvent.click(screen.getByRole("radio", { name: "Video" }))

    await waitFor(() => expect(checked(group)).toBe("In person"))
  })
})
