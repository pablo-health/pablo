// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { ApiError } from "@/lib/api/client"

const verifyPracticeHold = vi.hoisted(() => vi.fn())
const replace = vi.hoisted(() => vi.fn())
const refresh = vi.hoisted(() => vi.fn())

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace, refresh }) }))
vi.mock("@/lib/api/practiceHold", () => ({ verifyPracticeHold }))

import { HoldVerificationForm } from "../HoldVerificationForm"

const FIELDS = [
  { name: "number", label: "Registry number", options: null, max_length: 20 },
  { name: "state", label: "State", options: ["NY", "NJ"], max_length: 200 },
]

async function fillAndSubmit() {
  await userEvent.type(screen.getByLabelText("Registry number"), "1234567893")
  await userEvent.selectOptions(screen.getByLabelText("State"), "NJ")
  await userEvent.click(screen.getByRole("button", { name: "Continue" }))
}

describe("HoldVerificationForm", () => {
  beforeEach(() => vi.clearAllMocks())

  it("sends the named fields and opens the app when the hold is released", async () => {
    verifyPracticeHold.mockResolvedValue({ released: true, message: "Thanks." })
    render(<HoldVerificationForm fields={FIELDS} />)

    await fillAndSubmit()

    expect(verifyPracticeHold).toHaveBeenCalledWith({ number: "1234567893", state: "NJ" })
    expect(replace).toHaveBeenCalledWith("/dashboard")
    expect(refresh).toHaveBeenCalled()
  })

  it("stays and shows the verifier's message when the hold stays", async () => {
    verifyPracticeHold.mockResolvedValue({ released: false, message: "That number did not match." })
    render(<HoldVerificationForm fields={FIELDS} />)

    await fillAndSubmit()

    expect(await screen.findByRole("alert")).toHaveTextContent("That number did not match.")
    expect(replace).not.toHaveBeenCalled()
    expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled()
  })

  it("shows a refusal from the server", async () => {
    verifyPracticeHold.mockRejectedValue(new ApiError("RATE_LIMITED", "Too many requests.", {}, 429))
    render(<HoldVerificationForm fields={FIELDS} />)

    await fillAndSubmit()

    expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests.")
    expect(replace).not.toHaveBeenCalled()
  })

  it("caps a text field at its length and offers a choice field's options", () => {
    render(<HoldVerificationForm fields={FIELDS} />)

    expect(screen.getByLabelText("Registry number")).toHaveAttribute("maxLength", "20")
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose…", "NY", "NJ"])
  })
})
