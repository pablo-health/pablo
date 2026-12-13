// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { screen, within } from "@testing-library/react"
import type { CalendarGroupSession } from "@/types/groups"
import type { AppointmentResponse } from "@/types/scheduling"
import { renderWithProviders } from "@/test/renderWithProviders"
import { TodayPanel, formatLastVisit } from "../TodayPanel"

const useDashboardSummary = vi.hoisted(() => vi.fn())
const useCompanionDevices = vi.hoisted(() => vi.fn())

vi.mock("@/hooks/useDashboard", () => ({
  useDashboardSummary: (...args: unknown[]) => useDashboardSummary(...args),
}))

vi.mock("@/hooks/useCompanionDevices", () => ({
  useCompanionDevices: (...args: unknown[]) => useCompanionDevices(...args),
}))

vi.mock("@/hooks/usePreferences", () => ({
  useUserTimeZone: () => "America/New_York",
}))

// jsdom has no navigator.platform — mock companion as available so tests
// that exercise the "Start session" deep link don't need to know about
// platform detection internals.
vi.mock("@/lib/companion", () => ({
  isMacOS: () => true,
  companionPlatform: () => "macos",
  isCompanionAvailable: () => true,
  companionNeedsServerAddress: () => false,
}))

function makeAppointment(
  overrides: Partial<AppointmentResponse> = {},
): AppointmentResponse {
  return {
    id: "appt-1",
    user_id: "user-1",
    patient_id: "patient-1",
    title: "Jordan Rivera",
    start_at: "2026-05-07T13:00:00Z",
    end_at: "2026-05-07T13:50:00Z",
    duration_minutes: 50,
    status: "confirmed",
    session_type: "individual",
    video_link: null,
    video_platform: null,
    notes: null,
    note_type: "soap",
    recurrence_rule: null,
    recurring_appointment_id: null,
    recurrence_index: null,
    is_exception: false,
    google_event_id: null,
    google_sync_status: null,
    session_id: null,
    created_at: "2026-05-01T00:00:00Z",
    updated_at: null,
    ...overrides,
  }
}

function mockSummary(
  today_appointments: AppointmentResponse[],
  last_visit_by_patient: Record<string, string | null> = {},
  isLoading = false,
  chartUpdates: {
    pending_chart_updates_by_patient?: Record<string, number>
    pending_chart_updates_total?: number
  } = {},
) {
  useDashboardSummary.mockReturnValue({
    data: { today_appointments, last_visit_by_patient, ...chartUpdates },
    isLoading,
  })
}

function renderPanel() {
  return renderWithProviders(<TodayPanel />)
}

describe("TodayPanel", () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date("2026-05-07T08:00:00Z"))
    // Default: one enrolled companion install (Start Session path).
    useCompanionDevices.mockReturnValue({
      data: [{ install_id: "dev-1", platform: "mac" }],
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it("lists a group's meeting in time order among the appointments", () => {
    const meeting: CalendarGroupSession = {
      id: "s1",
      group_id: "g1",
      // 6 PM in New York, between the two appointments.
      start_at: "2026-05-07T22:00:00Z",
      end_at: "2026-05-07T23:30:00Z",
      status: "scheduled",
      group_name: "Tuesday group",
      place: "in_person",
      room: "Room 2",
      present_count: 0,
      active_count: 8,
    }
    useDashboardSummary.mockReturnValue({
      data: {
        today_appointments: [
          makeAppointment({
            id: "late",
            title: "Late client",
            start_at: "2026-05-07T23:45:00Z",
            end_at: "2026-05-08T00:35:00Z",
          }),
          makeAppointment({ id: "early", title: "Early client" }),
        ],
        today_group_sessions: [meeting],
        last_visit_by_patient: {},
      },
      isLoading: false,
    })

    renderPanel()

    const rows = screen.getAllByRole("listitem")
    expect(rows.map((r) => r.textContent?.match(/Early client|Tuesday group|Late client/)?.[0])).toEqual(
      ["Early client", "Tuesday group", "Late client"],
    )
    const group = within(rows[1])
    expect(group.getByText("6:00 PM")).toBeInTheDocument()
    expect(group.getByText(/90 min · 8 members · Room 2/)).toBeInTheDocument()
    expect(group.getByRole("link", { name: "Start session" })).toHaveAttribute(
      "href",
      "/dashboard/groups/g1/sessions/s1",
    )
  })

  it("does not count the day empty while a group meets", () => {
    useDashboardSummary.mockReturnValue({
      data: {
        today_appointments: [],
        today_group_sessions: [
          {
            id: "s1",
            group_id: "g1",
            start_at: "2026-05-07T22:00:00Z",
            end_at: "2026-05-07T23:30:00Z",
            status: "ended",
            group_name: "Tuesday group",
            place: "video",
            room: null,
            present_count: 6,
            active_count: 8,
          },
        ],
        last_visit_by_patient: {},
      },
      isLoading: false,
    })

    renderPanel()

    expect(screen.queryByText(/no sessions today/i)).not.toBeInTheDocument()
    expect(screen.getByText(/6 of 8 members · Video/)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute(
      "href",
      "/dashboard/groups/g1/sessions/s1",
    )
  })

  it("shows the empty state with Pablo when there are no appointments", () => {
    mockSummary([])

    renderPanel()

    expect(screen.getByText(/no sessions today/i)).toBeInTheDocument()
    expect(screen.getByAltText(/pablo bear/i)).toBeInTheDocument()
  })

  // A failed load used to fall through to "No sessions today", which tells a
  // clinician with a full day that it is empty.
  it("says the sessions didn't load, with a retry, instead of an empty day", () => {
    const refetch = vi.fn()
    useDashboardSummary.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      refetch,
    })

    renderPanel()

    expect(screen.getByText("Today’s sessions didn’t load.")).toBeInTheDocument()
    expect(screen.queryByText(/no sessions today/i)).not.toBeInTheDocument()
    screen.getByRole("button", { name: "Try again" }).click()
    expect(refetch).toHaveBeenCalledTimes(1)
  })

  describe("chart updates waiting", () => {
    it("shows the count on a scheduled client's row, linking to the chart", () => {
      mockSummary(
        [
          makeAppointment({ id: "a-1", patient_id: "patient-1", title: "Jordan Rivera" }),
          makeAppointment({ id: "a-2", patient_id: "patient-2", title: "Sam Lee" }),
        ],
        {},
        false,
        { pending_chart_updates_by_patient: { "patient-1": 3 }, pending_chart_updates_total: 1 },
      )

      renderPanel()

      const link = screen.getByRole("link", { name: "3 chart updates waiting" })
      expect(link).toHaveAttribute("href", "/dashboard/patients/patient-1")
      const [jordan, sam] = screen.getAllByRole("listitem")
      expect(jordan).toContainElement(link)
      // A client with nothing waiting gets nothing extra.
      expect(sam).not.toHaveTextContent(/chart update/)
    })

    it("says one update in the singular", () => {
      mockSummary([makeAppointment()], {}, false, {
        pending_chart_updates_by_patient: { "patient-1": 1 },
        pending_chart_updates_total: 1,
      })

      renderPanel()

      expect(screen.getByRole("link", { name: "1 chart update waiting" })).toBeInTheDocument()
    })

    it("counts clients with updates under the heading, linking to the list", () => {
      mockSummary([], {}, false, {
        pending_chart_updates_by_patient: {},
        pending_chart_updates_total: 4,
      })

      renderPanel()

      const link = screen.getByRole("link", { name: "4 clients have chart updates waiting" })
      expect(link).toHaveAttribute("href", "/dashboard/patients")
      // Shown on an empty day too: the updates are not about today's sessions.
      expect(screen.getByText(/no sessions today/i)).toBeInTheDocument()
    })

    it("names one client in the singular", () => {
      mockSummary([], {}, false, { pending_chart_updates_total: 1 })

      renderPanel()

      expect(
        screen.getByRole("link", { name: "1 client has chart updates waiting" }),
      ).toBeInTheDocument()
    })

    it("shows nothing when nothing is waiting", () => {
      mockSummary([makeAppointment()], {}, false, {
        pending_chart_updates_by_patient: {},
        pending_chart_updates_total: 0,
      })

      renderPanel()

      expect(screen.queryByText(/chart update/)).not.toBeInTheDocument()
    })
  })

  it("renders appointments sorted by start time", () => {
    mockSummary([
      makeAppointment({
        id: "a-late",
        title: "Afternoon",
        start_at: "2026-05-07T18:00:00Z",
      }),
      makeAppointment({
        id: "a-early",
        title: "Morning",
        start_at: "2026-05-07T09:00:00Z",
      }),
    ])

    renderPanel()

    const items = screen.getAllByRole("listitem")
    expect(items[0]).toHaveTextContent("Morning")
    expect(items[1]).toHaveTextContent("Afternoon")
  })

  it("shows Start session when a companion install is enrolled", () => {
    mockSummary([makeAppointment({ id: "appt-x" })])

    renderPanel()

    // The launch flow renders a real anchor whose href is the domain-verified
    // launch_url (prefetched on hover/focus). It's a link so macOS Safari
    // routes the Universal Link from an actual user-activated click — the old
    // pablohealth:// appointment-id anchor is gone.
    expect(
      screen.getByRole("link", { name: /start session/i }),
    ).toBeInTheDocument()
  })

  it("offers Download Pablo Companion when no install is enrolled", () => {
    useCompanionDevices.mockReturnValue({ data: [] })
    mockSummary([makeAppointment({ id: "appt-x" })])

    renderPanel()

    expect(
      screen.getByRole("button", { name: /download pablo companion/i }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole("button", { name: /^start session$/i }),
    ).not.toBeInTheDocument()
  })

  it("does not offer Download when the device check fails, and offers a retry", () => {
    const refetch = vi.fn()
    useCompanionDevices.mockReturnValue({
      data: undefined,
      isError: true,
      refetch,
    })
    mockSummary([makeAppointment({ id: "appt-x" })])

    renderPanel()

    expect(
      screen.queryByRole("button", { name: /download pablo companion/i }),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole("link", { name: /start session/i }),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole("button", { name: /don't have it yet/i }),
    ).not.toBeInTheDocument()

    screen.getByRole("button", { name: /try again/i }).click()
    expect(refetch).toHaveBeenCalledOnce()
  })

  it("links already-recorded appointments to the web session detail", () => {
    mockSummary([makeAppointment({ status: "completed", session_id: "sess-99" })])

    renderPanel()

    const open = screen.getByRole("link", { name: /^open$/i })
    expect(open).toHaveAttribute("href", "/dashboard/sessions/sess-99")
  })

  it("shows a started visit by its session, not as Scheduled", () => {
    mockSummary([
      makeAppointment({ session_id: "sess-5", session_status: "pending_review" }),
    ])

    renderPanel()

    expect(screen.getByText("Ready to sign")).toBeInTheDocument()
    expect(screen.queryByText("Scheduled")).not.toBeInTheDocument()
  })

  it("surfaces last-visit hint when the summary resolves it", () => {
    mockSummary(
      [makeAppointment({ patient_id: "patient-7" })],
      // 4 weeks before the appointment.
      { "patient-7": "2026-04-09T13:00:00Z" },
    )

    renderPanel()

    expect(screen.getByText(/last visit 4w ago/i)).toBeInTheDocument()
  })
})

describe("formatLastVisit", () => {
  const futureAppt = "2026-05-07T13:00:00Z"

  it("returns null when there's no prior session", () => {
    expect(formatLastVisit(null, futureAppt)).toBeNull()
  })

  it("returns null when last visit is after the appointment (data churn)", () => {
    expect(formatLastVisit("2026-06-01T00:00:00Z", futureAppt)).toBeNull()
  })

  it("uses 'yesterday' for one day ago", () => {
    expect(formatLastVisit("2026-05-06T13:00:00Z", futureAppt)).toBe(
      "last visit yesterday",
    )
  })

  it("uses days for under a week", () => {
    expect(formatLastVisit("2026-05-04T13:00:00Z", futureAppt)).toBe(
      "last visit 3d ago",
    )
  })

  it("uses weeks for under two months", () => {
    expect(formatLastVisit("2026-04-09T13:00:00Z", futureAppt)).toBe(
      "last visit 4w ago",
    )
  })

  it("falls back to months for older visits", () => {
    expect(formatLastVisit("2025-12-01T13:00:00Z", futureAppt)).toBe(
      "last visit 5mo ago",
    )
  })
})
