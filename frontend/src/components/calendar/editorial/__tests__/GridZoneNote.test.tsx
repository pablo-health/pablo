// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect } from "vitest"
import { render, screen } from "@testing-library/react"
import { GridZoneNote, zoneName } from "../GridZoneNote"

// vitest runs with TZ=UTC, so the device's zone here is UTC.
const JUNE = new Date(Date.UTC(2026, 5, 5, 12))
const DECEMBER = new Date(Date.UTC(2026, 11, 7, 12))

describe("GridZoneNote", () => {
  it("names both zones when the setting differs from the device", () => {
    render(<GridZoneNote timeZone="America/Los_Angeles" now={JUNE} />)
    expect(screen.getByTestId("calendar-zone-note")).toHaveTextContent(
      "Times are in Coordinated Universal Time, this device's time zone. Your hours are set in Pacific Time.",
    )
  })

  it("says nothing when the setting and the device agree", () => {
    render(<GridZoneNote timeZone="UTC" now={JUNE} />)
    expect(screen.queryByTestId("calendar-zone-note")).toBeNull()
  })

  it("says nothing for a different zone name on the same clock", () => {
    render(<GridZoneNote timeZone="Etc/GMT" now={JUNE} />)
    expect(screen.queryByTestId("calendar-zone-note")).toBeNull()
  })

  it("decides for the date it is given, not for today", () => {
    // London shares UTC's clock in winter and is an hour ahead in summer.
    const { rerender } = render(<GridZoneNote timeZone="Europe/London" now={DECEMBER} />)
    expect(screen.queryByTestId("calendar-zone-note")).toBeNull()
    rerender(<GridZoneNote timeZone="Europe/London" now={JUNE} />)
    expect(screen.queryByTestId("calendar-zone-note")).not.toBeNull()
  })

  it("says nothing before the setting has loaded", () => {
    render(<GridZoneNote now={JUNE} />)
    expect(screen.queryByTestId("calendar-zone-note")).toBeNull()
  })

  it("names a zone the way a reader would", () => {
    expect(zoneName("America/New_York", JUNE)).toBe("Eastern Time")
  })
})
