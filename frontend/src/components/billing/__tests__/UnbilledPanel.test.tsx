// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Unbilled lists the caller's own signed visits, so a staff member, who signs
 * none, is sent on: a biller to Claims, or to balances when the practice files
 * no claims here. A clinician gets the queue.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import { UnbilledPanel } from "../UnbilledPanel"

const status = vi.hoisted(() => ({ data: undefined as Record<string, unknown> | undefined, isError: false }))
const claims = vi.hoisted(() => ({ shows: true as boolean | undefined }))
const useUnbilledQueue = vi.hoisted(() => vi.fn())

vi.mock("next/navigation", () => ({
  redirect: (href: string) => {
    throw new Error(`NEXT_REDIRECT ${href}`)
  },
}))
vi.mock("@/components/settings/useSettingsPreferences", () => ({ useSettingsUserStatus: () => status }))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => claims.shows }))
vi.mock("../billingSlots.extensions", () => ({ useFilesClaims: () => true }))
vi.mock("@/hooks/useBilling", () => ({ useUnbilledQueue: () => useUnbilledQueue() }))
vi.mock("@/hooks/usePayments", () => ({ useCardPaymentsConfigured: () => true }))
vi.mock("@/hooks/usePreferences", () => ({ useUserTimeZone: () => "America/New_York" }))
vi.mock("@/hooks/usePeopleTerm", () => ({
  usePeopleTerm: () => ({ one: "client", many: "clients", One: "Client", Many: "Clients" }),
  useSessionWords: () => ({ one: "visit", many: "visits", One: "Visit", Many: "Visits" }),
}))
vi.mock("../BillingPanel", () => ({ BillingPanel: ({ children }: { children: React.ReactNode }) => <>{children}</> }))
vi.mock("../BillerExport", () => ({ BillerExport: () => null }))
vi.mock("../CredentialingPrompt", () => ({ CredentialingPrompt: () => null }))
vi.mock("../claims/ClaimReminders", () => ({ ClaimReminders: () => null }))
vi.mock("../claims/RemittanceHolds", () => ({ RemittanceHolds: () => null }))

const STAFF_BILLER = { member_kind: "staff", practice_roles: ["biller"] }

beforeEach(() => {
  status.data = undefined
  status.isError = false
  claims.shows = true
  useUnbilledQueue.mockReset()
  useUnbilledQueue.mockReturnValue({ data: { items: [] }, isLoading: false })
})

describe("UnbilledPanel", () => {
  it("shows a clinician their own queue", () => {
    status.data = { member_kind: "clinician", practice_roles: ["biller"] }
    render(<UnbilledPanel />)
    expect(screen.getByText("Nothing unbilled")).toBeInTheDocument()
  })

  it("sends a staff biller to Claims", () => {
    status.data = STAFF_BILLER
    expect(() => render(<UnbilledPanel />)).toThrow("NEXT_REDIRECT /dashboard/billing/claims")
    expect(useUnbilledQueue).not.toHaveBeenCalled()
  })

  it("sends a staff biller to balances when the practice files no claims", () => {
    status.data = STAFF_BILLER
    claims.shows = false
    expect(() => render(<UnbilledPanel />)).toThrow("NEXT_REDIRECT /dashboard/billing/balances")
  })

  it("sends a staff member without the biller role to Settings", () => {
    status.data = { member_kind: "staff", practice_roles: ["front_desk"] }
    expect(() => render(<UnbilledPanel />)).toThrow("NEXT_REDIRECT /dashboard/settings")
  })

  it.each([
    ["who is asking", undefined, true],
    ["the practice's claims answer", STAFF_BILLER, undefined],
  ])("shows no queue while waiting for %s", (_what, me, shows) => {
    status.data = me
    claims.shows = shows
    const { container } = render(<UnbilledPanel />)
    expect(container).toBeEmptyDOMElement()
    expect(screen.queryByText(/has been paid/)).toBeNull()
    expect(useUnbilledQueue).not.toHaveBeenCalled()
  })

  it("shows the queue when who is asking can't be read", () => {
    status.isError = true
    render(<UnbilledPanel />)
    expect(screen.getByText("Nothing unbilled")).toBeInTheDocument()
  })
})
