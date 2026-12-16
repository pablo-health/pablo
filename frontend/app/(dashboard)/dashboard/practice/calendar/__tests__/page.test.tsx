// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { createAppQueryClient } from "@/components/providers"
import { ApiError } from "@/lib/api/client"
import type { CalendarBlock, PracticeSummary } from "@/lib/api/practiceOverview"
import PracticeCalendarPage from "../page"

const getPracticeCalendar = vi.hoisted(() => vi.fn())
const getPracticeSummary = vi.hoisted(() => vi.fn())

vi.mock("@/lib/api/practiceOverview", () => ({
  getPracticeCalendar: (...args: unknown[]) => getPracticeCalendar(...args),
  getPracticeSummary: (...args: unknown[]) => getPracticeSummary(...args),
}))
vi.mock("@/hooks/usePreferences", () => ({
  useUserTimeZone: () => "America/New_York",
}))

function summaryRow(clinician_id: string, name: string | null) {
  return {
    clinician_id,
    name,
    active_clients: 0,
    sessions: 0,
    group_sessions: 0,
    unfinalized_notes: 0,
    open_claims: 0,
    denied_claims: 0,
    collected_cents: 0,
    insurance_paid_cents: 0,
  }
}

const SUMMARY: PracticeSummary = {
  clinicians: [summaryRow("clin-ana", "Ana Reyes"), summaryRow("clin-ben", "Ben Okafor")],
  unattributed_collected_cents: 0,
}

function block(overrides: Partial<CalendarBlock>): CalendarBlock {
  return {
    id: "b",
    kind: "appointment",
    clinician_ids: ["clin-ana"],
    start_at: "2026-12-14T15:00:00Z",
    end_at: "2026-12-14T15:50:00Z",
    status: "confirmed",
    patient_id: null,
    first_name: null,
    last_name: null,
    group_name: null,
    ...overrides,
  }
}

// Wednesday 2026-12-16 in New York: the week runs Mon 14 to Sun 20.
const NOW = new Date("2026-12-16T15:00:00Z")

const WEEK: CalendarBlock[] = [
  // Mon 10:00 New York, a client this owner holds no grant on.
  block({ id: "ana-mon" }),
  // Tue 23:30 to Wed 00:30 New York: it sits on Tuesday.
  block({
    id: "ana-late",
    start_at: "2026-12-16T04:30:00Z",
    end_at: "2026-12-16T05:30:00Z",
    patient_id: "p-2",
    first_name: "Sam",
    last_name: "Lee",
  }),
  // Wed 11:00 New York.
  block({
    id: "ben-wed",
    clinician_ids: ["clin-ben"],
    start_at: "2026-12-16T16:00:00Z",
    end_at: "2026-12-16T16:50:00Z",
    patient_id: "p-1",
    first_name: "Jo",
    last_name: "Park",
  }),
  // Thu, led by both.
  block({
    id: "grp-thu",
    kind: "group",
    clinician_ids: ["clin-ana", "clin-ben"],
    start_at: "2026-12-17T23:00:00Z",
    end_at: "2026-12-18T00:30:00Z",
    status: "scheduled",
    group_name: "Grief circle",
  }),
  // Fri, cancelled.
  block({
    id: "ana-fri",
    start_at: "2026-12-18T15:00:00Z",
    end_at: "2026-12-18T15:50:00Z",
    status: "cancelled",
  }),
]

let consoleError: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] })
  vi.setSystemTime(NOW)
  getPracticeCalendar.mockReset()
  getPracticeSummary.mockReset()
  getPracticeSummary.mockResolvedValue(SUMMARY)
  consoleError = vi.spyOn(console, "error")
})

afterEach(() => {
  vi.useRealTimers()
  consoleError.mockRestore()
})

function renderPage() {
  const showToast = vi.fn()
  const view = render(
    <QueryClientProvider client={createAppQueryClient(showToast)}>
      <PracticeCalendarPage />
    </QueryClientProvider>,
  )
  return { ...view, showToast }
}

/** The text of each block in the day column labelled `day`, e.g. "Mon, Dec 14". */
function dayBlocks(day: string): string[] {
  return within(screen.getByRole("region", { name: day }))
    .queryAllByTestId("practice-block")
    .map((el) => el.textContent ?? "")
}

async function loaded() {
  await screen.findByRole("region", { name: "Mon, Dec 14" })
  await screen.findByRole("checkbox", { name: "Ana Reyes" })
}

describe("PracticeCalendarPage", () => {
  it("asks for this week, Monday to Monday in the clinician's zone", async () => {
    getPracticeCalendar.mockResolvedValue({ blocks: [] })
    renderPage()

    await waitFor(() => expect(getPracticeCalendar).toHaveBeenCalled())
    expect(getPracticeCalendar.mock.calls[0][0]).toEqual({
      start: "2026-12-14T05:00:00.000Z",
      end: "2026-12-21T05:00:00.000Z",
    })
  })

  it("puts each clinician's blocks in their day columns, with names from the summary", async () => {
    getPracticeCalendar.mockResolvedValue({ blocks: WEEK })
    renderPage()
    await loaded()

    expect(dayBlocks("Mon, Dec 14")).toEqual([expect.stringContaining("Ana Reyes")])
    expect(dayBlocks("Tue, Dec 15")).toEqual([expect.stringContaining("Sam Lee")])
    expect(dayBlocks("Wed, Dec 16")).toEqual([
      expect.stringMatching(/Jo Park.*Ben Okafor/),
    ])
    expect(dayBlocks("Sat, Dec 19")).toEqual([])
  })

  it("hides a clinician's blocks when unticked, keeping a group another clinician leads", async () => {
    getPracticeCalendar.mockResolvedValue({ blocks: WEEK })
    renderPage()
    await loaded()

    fireEvent.click(screen.getByRole("checkbox", { name: "Ana Reyes" }))

    expect(dayBlocks("Mon, Dec 14")).toEqual([])
    expect(dayBlocks("Fri, Dec 18")).toEqual([])
    expect(dayBlocks("Wed, Dec 16")).toHaveLength(1)
    expect(dayBlocks("Thu, Dec 17")).toEqual([expect.stringContaining("Grief circle")])

    // With everyone unticked the week is still there, only empty.
    fireEvent.click(screen.getByRole("checkbox", { name: "Ben Okafor" }))
    expect(dayBlocks("Thu, Dec 17")).toEqual([])
    expect(screen.queryByText("Nothing scheduled this week.")).toBeNull()
  })

  it("reads Client without a grant, names every leader of a group, and mutes a cancellation", async () => {
    getPracticeCalendar.mockResolvedValue({ blocks: WEEK })
    renderPage()
    await loaded()

    const [monday] = dayBlocks("Mon, Dec 14")
    expect(monday).toContain("Client")
    expect(monday).toContain("Confirmed")
    const [group] = dayBlocks("Thu, Dec 17")
    expect(group).toContain("Group: Grief circle")
    expect(group).toContain("Ana Reyes, Ben Okafor")
    expect(group).toContain("Scheduled")

    const friday = within(screen.getByRole("region", { name: "Fri, Dec 18" })).getByTestId(
      "practice-block",
    )
    expect(friday).toHaveTextContent("Cancelled")
    expect(friday).toHaveClass("opacity-60")
    const [mon] = within(screen.getByRole("region", { name: "Mon, Dec 14" })).getAllByTestId(
      "practice-block",
    )
    expect(mon).not.toHaveClass("opacity-60")
  })

  it("calls a clinician the summary has no name for Unnamed clinician", async () => {
    getPracticeSummary.mockResolvedValue({
      ...SUMMARY,
      clinicians: [SUMMARY.clinicians[0], summaryRow("clin-ben", null)],
    })
    getPracticeCalendar.mockResolvedValue({ blocks: WEEK })
    renderPage()
    await loaded()

    expect(dayBlocks("Wed, Dec 16")).toEqual([expect.stringContaining("Unnamed clinician")])
    expect(screen.getByRole("checkbox", { name: "Unnamed clinician" })).toBeChecked()
  })

  it("says so when the week is empty, and moves a week at a time", async () => {
    getPracticeCalendar.mockResolvedValue({ blocks: [] })
    renderPage()

    expect(await screen.findByText("Nothing scheduled this week.")).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: "Next" }))
    await waitFor(() =>
      expect(getPracticeCalendar).toHaveBeenLastCalledWith(
        { start: "2026-12-21T05:00:00.000Z", end: "2026-12-28T05:00:00.000Z" },
      ),
    )
    fireEvent.click(screen.getByRole("button", { name: "Previous" }))
    fireEvent.click(screen.getByRole("button", { name: "Previous" }))
    await waitFor(() =>
      expect(getPracticeCalendar).toHaveBeenLastCalledWith(
        { start: "2026-12-07T05:00:00.000Z", end: "2026-12-14T05:00:00.000Z" },
      ),
    )
    fireEvent.click(screen.getByRole("button", { name: "This week" }))
    expect(await screen.findByText(/Week of December 14, 2026/)).toBeInTheDocument()
  })

  it("tells anyone but the owner and admins who the page is for, without a toast or a console error", async () => {
    getPracticeCalendar.mockRejectedValue(
      new ApiError("NOT_PRACTICE_ADMIN", "Only the practice owner…", undefined, 403),
    )
    getPracticeSummary.mockRejectedValue(
      new ApiError("NOT_PRACTICE_ADMIN", "Only the practice owner…", undefined, 403),
    )
    const { showToast } = renderPage()

    expect(
      await screen.findByText("The practice calendar is for the practice owner and admins."),
    ).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Back to your desk" })).toHaveAttribute(
      "href",
      "/dashboard",
    )
    expect(screen.queryByTestId("practice-block")).toBeNull()
    expect(getPracticeCalendar).toHaveBeenCalledTimes(1)
    expect(showToast).not.toHaveBeenCalled()
    expect(consoleError).not.toHaveBeenCalled()
  })
})
