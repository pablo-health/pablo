// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { renderHook } from "@testing-library/react"
import { Pill, Users } from "lucide-react"

import type { NavItem } from "../sidebarExtensions"

const deployment = vi.hoisted(() => ({ features: {} as Record<string, boolean> }))
const account = vi.hoisted(() => ({
  value: { features: {} as Record<string, boolean>, resolved: false },
}))

vi.mock("@/lib/config", () => ({ useConfig: () => deployment }))
vi.mock("@/lib/featureGates.extensions", () => ({ useAccountFeatures: () => account.value }))

import { useNavVisibility } from "../sidebarVisibility"

const flagged: NavItem = {
  name: "Refills",
  href: "/dashboard/refills",
  icon: Pill,
  requiresFlag: "refill_requests",
}
const plain: NavItem = { name: "Clients", href: "/dashboard/patients", icon: Users }

/**
 * A staff member's landing waits while an item's answer is unknown, so the
 * base slot must say "not known yet" rather than "off" until per-account
 * features are in.
 */
describe("useNavVisibility", () => {
  beforeEach(() => {
    deployment.features = {}
    account.value = { features: {}, resolved: false }
  })

  it("answers undefined for a flagged item before account features resolve", () => {
    deployment.features = { refill_requests: true }
    const { result } = renderHook(() => useNavVisibility())
    expect(result.current(flagged)).toBeUndefined()
  })

  it("shows an unflagged item before account features resolve", () => {
    const { result } = renderHook(() => useNavVisibility())
    expect(result.current(plain)).toBe(true)
  })

  it("answers a flagged item from the feature list once resolved, on and off", () => {
    account.value = { features: { refill_requests: true }, resolved: true }
    const { result: on } = renderHook(() => useNavVisibility())
    expect(on.current(flagged)).toBe(true)

    account.value = { features: { refill_requests: false }, resolved: true }
    const { result: off } = renderHook(() => useNavVisibility())
    expect(off.current(flagged)).toBe(false)
  })
})
