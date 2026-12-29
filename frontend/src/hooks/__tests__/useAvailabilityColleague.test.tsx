// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The availability hooks hand a colleague's `userId` to the API call, so an
 * owner editing a colleague's week or time off never writes to their own.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { renderHook, waitFor } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { ReactNode } from "react"
import {
  useAvailabilityRules,
  useCreateAvailabilityRule,
  useDeleteAvailabilityRule,
} from "../useAvailability"
import { useAvailabilityWeek, useSaveAvailabilityWeek } from "../useAvailabilityWeek"
import * as availabilityApi from "@/lib/api/availability"
import * as weekApi from "@/lib/api/availabilityWeek"
import type {
  AvailabilityRule,
  AvailabilityRuleListResponse,
  AvailabilityWeek,
  CreateAvailabilityRuleRequest,
  SaveWeekRequest,
} from "@/types/availability"

vi.mock("@/lib/api/availability")
vi.mock("@/lib/api/availabilityWeek")

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  Wrapper.displayName = "QueryWrapper"
  return Wrapper
}

const TOKEN = "tok"
const newRule = {} as CreateAvailabilityRuleRequest
const week = {} as SaveWeekRequest

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(availabilityApi.listAvailabilityRules).mockResolvedValue(
    {} as AvailabilityRuleListResponse,
  )
  vi.mocked(availabilityApi.createAvailabilityRule).mockResolvedValue({} as AvailabilityRule)
  vi.mocked(availabilityApi.deleteAvailabilityRule).mockResolvedValue(undefined)
  vi.mocked(weekApi.getAvailabilityWeek).mockResolvedValue({} as AvailabilityWeek)
  vi.mocked(weekApi.saveAvailabilityWeek).mockResolvedValue({} as AvailabilityWeek)
})

describe.each([
  ["a colleague's", "ana"],
  ["the caller's own", null],
] as const)("availability hooks for %s schedule", (_label, userId) => {
  const args: [] | [string] = userId === null ? [] : [userId]

  it("reads the rules for that user", async () => {
    const { result } = renderHook(() => useAvailabilityRules(TOKEN, ...args), {
      wrapper: createWrapper(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(availabilityApi.listAvailabilityRules).toHaveBeenCalledWith(TOKEN, userId)
  })

  it("adds time off to that user", async () => {
    const { result } = renderHook(() => useCreateAvailabilityRule(TOKEN, ...args), {
      wrapper: createWrapper(),
    })
    await result.current.mutateAsync(newRule)
    expect(availabilityApi.createAvailabilityRule).toHaveBeenCalledWith(newRule, TOKEN, userId)
  })

  it("deletes the rule from that user", async () => {
    const { result } = renderHook(() => useDeleteAvailabilityRule(TOKEN, ...args), {
      wrapper: createWrapper(),
    })
    await result.current.mutateAsync("rule-1")
    expect(availabilityApi.deleteAvailabilityRule).toHaveBeenCalledWith("rule-1", TOKEN, userId)
  })

  it("reads that user's week", async () => {
    const { result } = renderHook(() => useAvailabilityWeek(...args), {
      wrapper: createWrapper(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(weekApi.getAvailabilityWeek).toHaveBeenCalledWith(userId)
  })

  it("saves that user's week", async () => {
    const { result } = renderHook(() => useSaveAvailabilityWeek(...args), {
      wrapper: createWrapper(),
    })
    await result.current.mutateAsync(week)
    expect(weekApi.saveAvailabilityWeek).toHaveBeenCalledWith(week, userId)
  })
})
