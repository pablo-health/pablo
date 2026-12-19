// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { RemoveClinicianDialog } from "../RemoveClinicianDialog"
import { ApiError } from "@/lib/api/client"

const refetch = vi.fn()
const removal = { error: null as unknown }

vi.mock("@/hooks/usePracticeMembers", () => ({
  useLeaverClients: () => ({
    data: {
      clients: [{ patient_id: "p1", first_name: "Xan", last_name: "Client" }],
      groups: [],
      receivers: [{ user_id: "c", name: "Casey Cho" }],
    },
    error: null,
    refetch,
  }),
  useRemovePracticeMember: () => ({
    mutate: (_vars: unknown, opts: { onError?: (error: unknown) => void }) => {
      opts.onError?.(removal.error)
    },
    isPending: false,
    isError: removal.error !== null,
    error: removal.error,
  }),
}))

async function refuseWith(error: ApiError) {
  removal.error = error
  render(<RemoveClinicianDialog clinician={{ user_id: "b", name: "Blair Bose" }} onClose={vi.fn()} />)
  const user = userEvent.setup()
  await user.selectOptions(screen.getByLabelText(/Hand their/), "c")
  await user.click(screen.getByRole("button", { name: "Remove Blair Bose" }))
}

describe("RemoveClinicianDialog refused", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    removal.error = null
  })

  it("reloads the clients and says why when they changed since the list loaded", async () => {
    await refuseWith(
      new ApiError("CLIENTS_CHANGED", "This clinician's clients changed. Check who takes each one and try again", {}, 409),
    )
    expect(refetch).toHaveBeenCalledTimes(1)
    expect(screen.getByRole("alert")).toHaveTextContent("clients changed")
  })

  it("does not reload on any other refusal", async () => {
    await refuseWith(new ApiError("NOT_PRACTICE_OWNER", "x", {}, 403))
    expect(refetch).not.toHaveBeenCalled()
  })
})
