// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** The chart's Groups card: which group, since when, the client's own marks; nothing when in none. */

import { describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"

import { ChartGroups } from "../ChartGroups"
import type { ClientGroup } from "@/types/groups"

const mockData = vi.fn()

vi.mock("@/hooks/useGroups", () => ({
  useClientGroups: () => ({ data: mockData() }),
}))

const GROUP: ClientGroup = {
  group_id: "g1",
  name: "Tuesday group",
  group_status: "active",
  membership: "active",
  joined_at: "2026-09-01T12:00:00Z",
  recent: [
    { start_at: "2026-09-08T22:00:00Z", status: "present" },
    { start_at: "2026-09-15T22:00:00Z", status: "late" },
  ],
}

describe("ChartGroups", () => {
  it("shows each group with when the client joined and their last marks", () => {
    mockData.mockReturnValue({ groups: [GROUP] })
    render(<ChartGroups patientId="p1" />)

    expect(screen.getByText("Tuesday group")).toBeInTheDocument()
    expect(screen.getByText(/^Member since/)).toBeInTheDocument()
    expect(screen.getByText("2 in a row")).toBeInTheDocument()
    expect(screen.getAllByRole("img")).toHaveLength(2)
  })

  it("says the client is waiting, with no marks, while on the waitlist", () => {
    mockData.mockReturnValue({ groups: [{ ...GROUP, membership: "waitlisted", recent: [] }] })
    render(<ChartGroups patientId="p1" />)

    expect(screen.getByText(/^On the waitlist since/)).toBeInTheDocument()
    expect(screen.queryByTestId("attendance-label")).toBeNull()
  })

  it("renders nothing for a client in no group", () => {
    mockData.mockReturnValue({ groups: [] })
    const { container } = render(<ChartGroups patientId="p1" />)
    expect(container).toBeEmptyDOMElement()
  })
})
