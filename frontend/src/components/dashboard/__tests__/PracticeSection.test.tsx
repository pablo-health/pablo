// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { createAppQueryClient } from "@/components/providers"
import { ApiError } from "@/lib/api/client"
import type { ClinicianSummary, PracticeSummary } from "@/lib/api/practiceOverview"
import { PracticeSection } from "../PracticeSection"

const getPracticeSummary = vi.hoisted(() => vi.fn())

vi.mock("@/lib/api/practiceOverview", () => ({
  getPracticeSummary: (...args: unknown[]) => getPracticeSummary(...args),
}))
vi.mock("@/hooks/usePreferences", () => ({
  useUserTimeZone: () => "America/New_York",
}))

function clinician(overrides: Partial<ClinicianSummary>): ClinicianSummary {
  return {
    clinician_id: "c-0",
    name: "Clinician",
    active_clients: 0,
    sessions: 0,
    group_sessions: 0,
    unfinalized_notes: 0,
    open_claims: 0,
    denied_claims: 0,
    collected_cents: 0,
    insurance_paid_cents: 0,
    ...overrides,
  }
}

const TWO: PracticeSummary = {
  clinicians: [
    clinician({
      clinician_id: "clin-ana",
      name: "Ana Reyes",
      active_clients: 14,
      sessions: 31,
      unfinalized_notes: 2,
      open_claims: 5,
      denied_claims: 1,
      collected_cents: 123400,
    }),
    clinician({ clinician_id: "clin-ben", name: null, sessions: 7, open_claims: 3 }),
  ],
  unattributed_collected_cents: 0,
}

let consoleError: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  getPracticeSummary.mockReset()
  consoleError = vi.spyOn(console, "error")
})

afterEach(() => {
  consoleError.mockRestore()
})

function renderSection() {
  const showToast = vi.fn()
  const client = createAppQueryClient(showToast)
  const view = render(
    <QueryClientProvider client={client}>
      <PracticeSection />
    </QueryClientProvider>,
  )
  return { ...view, showToast }
}

/** The cells of the row headed by `name`, in column order. */
function rowCells(name: string): string[] {
  const row = screen.getByRole("rowheader", { name }).closest("tr")!
  return within(row)
    .getAllByRole("cell")
    .map((cell) => cell.textContent ?? "")
}

describe("PracticeSection", () => {
  it("shows a row per clinician with their counts", async () => {
    getPracticeSummary.mockResolvedValue(TWO)
    renderSection()

    expect(await screen.findByRole("heading", { name: "Your practice" })).toBeInTheDocument()
    expect(rowCells("Ana Reyes")).toEqual(["31", "2", "51 denied"])
    expect(rowCells("Unnamed clinician")).toEqual(["7", "0", "3"])
    expect(screen.getAllByRole("row")).toHaveLength(3)
  })

  it("links to the practice calendar", async () => {
    getPracticeSummary.mockResolvedValue(TWO)
    renderSection()

    const link = await screen.findByRole("link", { name: "See the practice calendar" })
    expect(link).toHaveAttribute("href", "/dashboard/practice/calendar")
  })

  it("asks for the month in the clinician's zone", async () => {
    // 22:00 on 31 March in New York is already April in UTC.
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date("2026-04-01T02:00:00Z"))
    try {
      getPracticeSummary.mockResolvedValue(TWO)
      renderSection()

      await waitFor(() => expect(getPracticeSummary).toHaveBeenCalled())
      expect(getPracticeSummary.mock.calls[0][0]).toEqual({
        start: "2026-03-01T05:00:00.000Z",
        end: "2026-04-01T04:00:00.000Z",
        noteDays: 3,
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it("leaves money out", async () => {
    getPracticeSummary.mockResolvedValue(TWO)
    const { container } = renderSection()

    await screen.findByRole("heading", { name: "Your practice" })
    expect(container.textContent).not.toMatch(/1,?234|\$/)
  })

  it("renders nothing, and says nothing, on a 403", async () => {
    getPracticeSummary.mockRejectedValue(
      new ApiError("NOT_PRACTICE_ADMIN", "Only the practice owner…", undefined, 403),
    )
    const { container, showToast } = renderSection()

    await waitFor(() => expect(getPracticeSummary).toHaveBeenCalledTimes(1))
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(container).toBeEmptyDOMElement()
    expect(showToast).not.toHaveBeenCalled()
    expect(consoleError).not.toHaveBeenCalled()
  })

  it("renders nothing for a practice of one", async () => {
    getPracticeSummary.mockResolvedValue({
      clinicians: [TWO.clinicians[0]],
      unattributed_collected_cents: 0,
    })
    const { container } = renderSection()

    await waitFor(() => expect(getPracticeSummary).toHaveBeenCalled())
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(container).toBeEmptyDOMElement()
  })

  it("names no client and shows no id, for any fixture", async () => {
    getPracticeSummary.mockResolvedValue(TWO)
    const { container } = renderSection()

    await screen.findByRole("heading", { name: "Your practice" })
    const html = container.innerHTML
    for (const id of ["clin-ana", "clin-ben"]) expect(html).not.toContain(id)
    // Every name on screen is a clinician's, from the summary.
    expect(screen.getAllByRole("rowheader").map((h) => h.textContent)).toEqual([
      "Ana Reyes",
      "Unnamed clinician",
    ])
  })
})
