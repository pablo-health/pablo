// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useCallback, useState } from "react"

// One choice for every chart in this browser. Storage can be unavailable
// (private windows, blocked site data), and then the card starts folded.
export const CHART_DETAILS_KEY = "pablo.chart.detailsOpen"

function readOpen(): boolean {
  try {
    return window.localStorage.getItem(CHART_DETAILS_KEY) === "1"
  } catch {
    return false
  }
}

function writeOpen(open: boolean) {
  try {
    window.localStorage.setItem(CHART_DETAILS_KEY, open ? "1" : "0")
  } catch {
    // Storage unavailable: the choice holds for this page only.
  }
}

/** Whether the chart's details card is open, remembered across charts and reloads. */
export function useChartDetailsOpen(): [boolean, () => void] {
  const [open, setOpen] = useState(readOpen)
  const toggle = useCallback(() => {
    setOpen((was) => {
      writeOpen(!was)
      return !was
    })
  }, [])
  return [open, toggle]
}
