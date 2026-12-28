// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** A deployment's ClinicianCardExtras appears inside the card, above the invite form. */

import { describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"

import { ClinicianCard } from "../ClinicianCard"

vi.mock("../settingsSlots.extensions", () => ({
  ClinicianCardExtras: () => <p>A deployment&apos;s line</p>,
}))

vi.mock("@/hooks/usePracticeAdmins", () => ({
  usePracticeAdmins: () => ({ data: undefined }),
}))

vi.mock("../CalendarVisibilitySection", () => ({ CalendarVisibilitySection: () => null }))
vi.mock("../RemovedAppointmentsSection", () => ({ RemovedAppointmentsSection: () => null }))

vi.mock("@/hooks/usePracticeInvites", () => {
  const mutation = { mutate: vi.fn(), reset: vi.fn(), isPending: false, error: null }
  return {
    usePracticeInvites: () => ({ data: { invites: [] } }),
    useCreatePracticeInvite: () => mutation,
    useRevokePracticeInvite: () => mutation,
  }
})

describe("ClinicianCard slot", () => {
  it("renders the deployment's line above the invite form", () => {
    render(<ClinicianCard isOwner />)

    const line = screen.getByText("A deployment's line")
    const email = screen.getByRole("textbox", { name: "Email" })
    expect(screen.getByRole("region", { name: "Clinicians" })).toContainElement(line)
    expect(line.compareDocumentPosition(email) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(email.closest("form")?.contains(line)).toBe(false)
  })
})
