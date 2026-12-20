// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { screen, waitFor } from "@testing-library/react"
import { renderWithProviders } from "@/test/renderWithProviders"
import { NavBadge } from "../NavBadge"

const getInboxCount = vi.fn()
vi.mock("@/lib/api/inbox", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/inbox")>()),
  getInboxCount: (...a: unknown[]) => getInboxCount(...a),
}))

// Off: the base slot answers. On: a deployment's slot hides every kind.
let slotHidesAll = false
vi.mock("../navBadgeVisibility", async (importOriginal) => {
  const base = await importOriginal<typeof import("../navBadgeVisibility")>()
  return {
    useNavBadgeVisibility: () => (slotHidesAll ? () => false : base.useNavBadgeVisibility()),
  }
})

describe("NavBadge", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    slotHidesAll = false
  })

  it("shows the Inbox's open count where the base slot answers", async () => {
    getInboxCount.mockResolvedValue({ count: 4 })
    renderWithProviders(<NavBadge kind="inbox" />)

    expect(await screen.findByTestId("nav-badge-inbox")).toHaveTextContent("4")
    expect(getInboxCount).toHaveBeenCalledTimes(1)
  })

  it("shows nothing at zero", async () => {
    getInboxCount.mockResolvedValue({ count: 0 })
    renderWithProviders(<NavBadge kind="inbox" />)

    await waitFor(() => expect(getInboxCount).toHaveBeenCalled())
    expect(screen.queryByTestId("nav-badge-inbox")).not.toBeInTheDocument()
  })

  it("shows nothing, and never fetches the count, where the slot hides the kind", async () => {
    slotHidesAll = true
    getInboxCount.mockResolvedValue({ count: 4 })
    renderWithProviders(<NavBadge kind="inbox" />)

    // Let any query that did mount settle before asserting it never ran.
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.queryByTestId("nav-badge-inbox")).not.toBeInTheDocument()
    expect(getInboxCount).not.toHaveBeenCalled()
  })
})
