// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useEffect, useState } from "react"

const ONE_MINUTE_MS = 60_000

/**
 * The current time, for a component that shows something relative to it
 * (a now-line, a join button, "overdue").
 *
 * Read once when the component mounts and refreshed every `refreshMs`, so a
 * render stays pure: calling `new Date()` during render gives each render a
 * different answer, and the React Compiler may reuse an older one.
 */
export function useNow(refreshMs: number = ONE_MINUTE_MS): Date {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), refreshMs)
    return () => clearInterval(id)
  }, [refreshMs])
  return now
}
