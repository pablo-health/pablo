// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { ToastProvider } from "@/components/ui/Toast"
import type { CalendarGroupSession } from "@/types/groups"
import { EditorialCalendar } from "../EditorialCalendar"

let SESSIONS: CalendarGroupSession[] = []

vi.mock("@/hooks/useGroups", () => ({
  useGroupSessions: () => ({ data: { sessions: SESSIONS } }),
}))

vi.mock("@/hooks/useAppointments", () => ({
  useAppointmentList: () => ({ data: { data: [] } }),
  useUpdateAppointment: () => ({ mutate: vi.fn() }),
}))

vi.mock("@/hooks/usePatients", () => ({
  usePatientList: () => ({ data: { data: [] } }),
}))

vi.mock("@/lib/config", () => ({
  useConfig: () => ({ dataMode: "api" }),
}))

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
}))

function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={qc}>
      <ToastProvider>{children}</ToastProvider>
    </QueryClientProvider>
  )
  Wrapper.displayName = "TestQueryClientWrapper"
  return Wrapper
}

function renderCalendar(defaultView: "week" | "day" = "week") {
  return render(
    <EditorialCalendar
      theme="light"
      onSelectSlot={vi.fn()}
      onSelectAppointment={vi.fn()}
      onCreateNew={vi.fn()}
      defaultView={defaultView}
    />,
    { wrapper: wrap() },
  )
}

function meeting(overrides: Partial<CalendarGroupSession> = {}): CalendarGroupSession {
  const start = new Date()
  start.setHours(18, 0, 0, 0)
  return {
    id: "s1",
    group_id: "g1",
    start_at: start.toISOString(),
    end_at: new Date(start.getTime() + 90 * 60_000).toISOString(),
    status: "in_progress",
    group_name: "Tuesday group",
    place: "in_person",
    room: "Room 2",
    present_count: 6,
    active_count: 8,
    ...overrides,
  }
}

describe("group sessions on the calendar", () => {
  const ORIGINAL_TZ = process.env.TZ

  afterEach(() => {
    process.env.TZ = ORIGINAL_TZ
    SESSIONS = []
  })

  it.each(["week", "day"] as const)(
    "draws one block with the member count in the %s view",
    (view) => {
      SESSIONS = [meeting()]
      renderCalendar(view)
      const blocks = screen.getAllByTestId("group-session")
      expect(blocks).toHaveLength(1)
      expect(within(blocks[0]).getByText("Tuesday group")).toBeInTheDocument()
      expect(within(blocks[0]).getByText("6 of 8 members")).toBeInTheDocument()
      expect(within(blocks[0]).getByText("6 of 8")).toHaveClass("ed-members-short")
      expect(blocks[0]).toHaveAccessibleName(
        "Tuesday group at 6:00 PM, 6 of 8 members — In progress",
      )
    },
  )

  it("counts the members who belong before the session starts", () => {
    SESSIONS = [meeting({ status: "scheduled", present_count: 0 })]
    renderCalendar()
    expect(within(screen.getByTestId("group-session")).getByText("8 members")).toBeInTheDocument()
  })

  it("hides a cancelled meeting like any cancelled appointment", () => {
    SESSIONS = [meeting({ status: "cancelled" })]
    renderCalendar()
    expect(screen.queryByTestId("group-session")).not.toBeInTheDocument()
  })

  it("opens a peek with Start session and Open group", () => {
    SESSIONS = [meeting({ status: "scheduled", present_count: 0 })]
    renderCalendar()
    fireEvent.click(screen.getByTestId("group-session"))
    const peek = screen.getByRole("dialog", { name: "Tuesday group session details" })
    expect(within(peek).getByText("Group · 8 members")).toBeInTheDocument()
    expect(within(peek).getByText("Room 2")).toBeInTheDocument()
    expect(within(peek).getByRole("link", { name: "Start session" })).toHaveAttribute(
      "href",
      "/dashboard/groups/g1/sessions/s1",
    )
    expect(within(peek).getByRole("link", { name: "Open group" })).toHaveAttribute(
      "href",
      "/dashboard/groups/g1",
    )
    fireEvent.keyDown(window, { key: "Escape" })
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  })

  it("places a New York group's 6 PM at the same moment on a Pacific screen", () => {
    process.env.TZ = "America/Los_Angeles"
    const today = new Date()
    const y = today.getFullYear()
    const m = String(today.getMonth() + 1).padStart(2, "0")
    const d = String(today.getDate()).padStart(2, "0")
    // 6 PM in New York, whichever side of daylight saving today is on.
    const offset = new Date(`${y}-${m}-${d}T12:00:00Z`)
      .toLocaleString("en-US", { timeZone: "America/New_York", timeZoneName: "short" })
      .includes("EDT")
      ? "-04:00"
      : "-05:00"
    const start = new Date(`${y}-${m}-${d}T18:00:00${offset}`)
    SESSIONS = [
      meeting({
        start_at: start.toISOString(),
        end_at: new Date(start.getTime() + 90 * 60_000).toISOString(),
      }),
    ]
    renderCalendar("day")
    expect(screen.getByTestId("group-session")).toHaveAccessibleName(
      "Tuesday group at 3:00 PM, 6 of 8 members — In progress",
    )
  })
})
