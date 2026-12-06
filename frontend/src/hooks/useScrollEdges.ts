// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useCallback, useEffect, useState, type RefObject } from "react"

export interface ScrollEdges {
  /** Content is scrolled past above the visible area. */
  above: boolean
  /** More content sits below the visible area. */
  below: boolean
}

/** Whether a scroll container has hidden content above or below, kept current on scroll and resize. */
export function useScrollEdges(ref: RefObject<HTMLElement | null>): ScrollEdges {
  const [edges, setEdges] = useState<ScrollEdges>({ above: false, below: false })

  const measure = useCallback(() => {
    const el = ref.current
    if (!el) return
    const above = el.scrollTop > 1
    // A pixel of slack: fractional heights leave the end a hair short of scrollHeight.
    const below = el.scrollTop + el.clientHeight < el.scrollHeight - 1
    setEdges((prev) => (prev.above === above && prev.below === below ? prev : { above, below }))
  }, [ref])

  useEffect(() => {
    const el = ref.current
    if (!el) return
    measure()
    el.addEventListener("scroll", measure, { passive: true })
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure)
    observer?.observe(el)
    for (const child of Array.from(el.children)) observer?.observe(child)
    return () => {
      el.removeEventListener("scroll", measure)
      observer?.disconnect()
    }
  }, [ref, measure])

  return edges
}
