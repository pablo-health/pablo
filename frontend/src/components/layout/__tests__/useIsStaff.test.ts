// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The member kind from /me/status, for the nav. `useIsStaffOnceKnown` says
 * nothing until status answers, so a link whose address depends on it can wait.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderHook } from "@testing-library/react"
import { useIsStaff, useIsStaffOnceKnown } from "../useIsStaff"

const status = vi.hoisted(() => ({
  value: { data: undefined, isError: false } as { data?: { member_kind: string }; isError: boolean },
}))

vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => status.value,
}))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => undefined }))

beforeEach(() => {
  status.value = { data: undefined, isError: false }
})

describe("useIsStaffOnceKnown", () => {
  it("is undefined while status loads, where useIsStaff already says false", () => {
    expect(renderHook(() => useIsStaffOnceKnown()).result.current).toBeUndefined()
    expect(renderHook(() => useIsStaff()).result.current).toBe(false)
  })

  it.each([
    ["staff", true],
    ["clinician", false],
  ])("is the answer once status has it: %s", (kind, expected) => {
    status.value = { data: { member_kind: kind }, isError: false }

    expect(renderHook(() => useIsStaffOnceKnown()).result.current).toBe(expected)
  })

  it("takes the member as a clinician when status cannot load", () => {
    status.value = { data: undefined, isError: true }

    expect(renderHook(() => useIsStaffOnceKnown()).result.current).toBe(false)
  })
})
