// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

const signOutAndClear = vi.hoisted(() => vi.fn())
const push = vi.hoisted(() => vi.fn())

vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }))
vi.mock("@tanstack/react-query", () => ({ useQueryClient: () => ({}) }))
vi.mock("@/lib/auth/signOutAndClear", () => ({ signOutAndClear }))
vi.mock("../HoldVerificationForm", () => ({
  HoldVerificationForm: ({ fields }: { fields: { label: string }[] }) => (
    <form aria-label="verification">{fields.map((f) => f.label).join(",")}</form>
  ),
}))

import { PracticeHoldNotice } from "../PracticeHoldNotice"

describe("PracticeHoldNotice", () => {
  it("shows the message with each email address as a mail link", () => {
    render(<PracticeHoldNotice message="Write to help@example.org to keep going." />)

    const link = screen.getByRole("link", { name: "help@example.org" })
    expect(link).toHaveAttribute("href", "mailto:help@example.org")
    expect(link.parentElement).toHaveTextContent("Write to help@example.org to keep going.")
  })

  it("shows the self-service form only when the hold has one", () => {
    const { rerender } = render(<PracticeHoldNotice message="Paused." />)
    expect(screen.queryByRole("form", { name: "verification" })).toBeNull()

    rerender(
      <PracticeHoldNotice
        message="Paused."
        verification={[{ name: "number", label: "Registry number", options: null, max_length: 20 }]}
      />,
    )
    expect(screen.getByRole("form", { name: "verification" })).toHaveTextContent("Registry number")
  })

  it("signs out to the sign-in page", async () => {
    render(<PracticeHoldNotice message="Paused." />)

    await userEvent.click(screen.getByRole("button", { name: "Sign out" }))

    expect(signOutAndClear).toHaveBeenCalledWith(expect.anything(), { push }, "/login")
  })
})
