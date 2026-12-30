// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, renderHook } from "@testing-library/react"
import { useNow } from "../useNow"

const START = new Date("2026-03-02T09:00:00Z")

describe("useNow", () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(START)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it("starts at the time the component mounted", () => {
    const { result } = renderHook(() => useNow())
    expect(result.current).toEqual(START)
  })

  it("keeps the same time between ticks, however often it re-renders", () => {
    const { result, rerender } = renderHook(() => useNow())
    const first = result.current
    vi.setSystemTime(new Date(START.getTime() + 30_000))
    rerender()
    expect(result.current).toBe(first)
  })

  it("moves forward once a minute", () => {
    const { result } = renderHook(() => useNow())
    act(() => {
      vi.advanceTimersByTime(60_000)
    })
    expect(result.current).toEqual(new Date(START.getTime() + 60_000))
  })

  it("refreshes on the interval it is given", () => {
    const { result } = renderHook(() => useNow(1_000))
    act(() => {
      vi.advanceTimersByTime(3_000)
    })
    expect(result.current).toEqual(new Date(START.getTime() + 3_000))
  })

  it("stops ticking once unmounted", () => {
    const { unmount } = renderHook(() => useNow())
    unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})
