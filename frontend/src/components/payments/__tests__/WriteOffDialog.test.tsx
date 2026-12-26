// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * WriteOffDialog tests: a failed collection says what was tried before it is
 * sent, and a refusal comes back in the server's own words.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { WriteOffDialog } from "../WriteOffDialog"
import { ApiError } from "@/lib/api/client"

const mockCreateWriteOff = vi.fn()

vi.mock("@/hooks/usePayments", () => ({
  useCreateWriteOff: () => ({ mutate: mockCreateWriteOff, isPending: false }),
}))

async function chooseReason(name: string) {
  render(<WriteOffDialog patientId="patient-1" balanceCents={4000} open onOpenChange={() => {}} />)
  await userEvent.click(screen.getByRole("combobox", { name: "Reason" }))
  await userEvent.click(screen.getByRole("option", { name }))
}

describe("WriteOffDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("asks for a note on a failed collection, and sends nothing without one", async () => {
    await chooseReason("Collection efforts failed")
    await userEvent.click(screen.getByRole("button", { name: "Write off" }))

    expect(screen.getByRole("alert")).toHaveTextContent(/what was done to collect/)
    expect(screen.getByLabelText("Note")).toHaveFocus()
    expect(mockCreateWriteOff).not.toHaveBeenCalled()
  })

  it("sends a failed collection with its note", async () => {
    await chooseReason("Collection efforts failed")
    await userEvent.type(screen.getByLabelText("Note"), "three statements, no answer")
    await userEvent.click(screen.getByRole("button", { name: "Write off" }))

    expect(mockCreateWriteOff).toHaveBeenCalledWith(
      {
        patientId: "patient-1",
        data: {
          amount_cents: 4000,
          reason: "failed_collection",
          note: "three statements, no answer",
        },
      },
      expect.anything(),
    )
  })

  it("shows the server's refusal for a balance an insurance claim produced", async () => {
    mockCreateWriteOff.mockImplementation((_vars, options) =>
      options?.onError?.(
        new ApiError(
          "FORBIDDEN",
          "Part of this balance came from an insurance claim, so only a practice admin can write it off.",
          undefined,
          403,
        ),
      ),
    )
    await chooseReason("Financial hardship")
    await userEvent.click(screen.getByRole("button", { name: "Write off" }))

    expect(screen.getByRole("alert")).toHaveTextContent(/only a practice admin/)
  })
})
