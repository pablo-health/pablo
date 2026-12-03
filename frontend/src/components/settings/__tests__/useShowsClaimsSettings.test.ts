// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { renderHook } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { BillingSetupState } from "@/lib/api/users"

type Prefs = {
  billing_setup_state?: BillingSetupState[] | null
  billing_setup_wants_credentialing?: boolean
}

const claims = vi.hoisted(() => ({ answer: true as boolean | undefined }))
const prefs = vi.hoisted(() => ({
  data: undefined as Prefs | undefined,
}))

vi.mock("@/components/billing/billingSlots.extensions", () => ({
  useFilesClaims: () => claims.answer,
}))
vi.mock("@/hooks/usePreferences", () => ({ usePreferences: () => ({ data: prefs.data }) }))

import { useShowsClaimsSettings } from "../useShowsClaimsSettings"

const shows = () => renderHook(() => useShowsClaimsSettings()).result.current

describe("useShowsClaimsSettings", () => {
  beforeEach(() => {
    claims.answer = true
    prefs.data = { billing_setup_state: null }
  })

  it.each([undefined, false])(
    "is false for a practice that answered self-pay only (wants credentialing: %s)",
    (wants) => {
      prefs.data = { billing_setup_state: ["self_pay"], billing_setup_wants_credentialing: wants }
      expect(shows()).toBe(false)
    },
  )

  it.each([
    ["self-pay and own insurance", { billing_setup_state: ["self_pay", "own_insurance"] }],
    ["a platform", { billing_setup_state: ["platform"] }],
    ["nothing yet", { billing_setup_state: null }],
    ["an empty answer", { billing_setup_state: [] }],
    ["no answer field at all", {}],
    [
      "self-pay only but asked for credentialing",
      { billing_setup_state: ["self_pay"], billing_setup_wants_credentialing: true },
    ],
  ] satisfies [string, Prefs][])(
    "follows useFilesClaims for %s",
    (_label, data) => {
      prefs.data = data
      expect(shows()).toBe(true)
    },
  )

  it("is false whatever the answer when the practice does not file claims", () => {
    claims.answer = false
    prefs.data = { billing_setup_state: ["own_insurance"] }
    expect(shows()).toBe(false)
    prefs.data = undefined
    expect(shows()).toBe(false)
  })

  it("is undefined while the preferences are loading", () => {
    prefs.data = undefined
    expect(shows()).toBeUndefined()
  })

  it("is undefined while the claims answer is unknown", () => {
    claims.answer = undefined
    prefs.data = { billing_setup_state: ["own_insurance"] }
    expect(shows()).toBeUndefined()
  })
})
