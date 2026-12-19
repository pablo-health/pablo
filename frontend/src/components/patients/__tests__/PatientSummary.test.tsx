// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * PatientSummary tests: the pinned line, the details card it opens, and the
 * badges in that card.
 *
 * The eligibility badge is present when a plan is on file, absent when there
 * is none (no plan is not a coverage status), and never worded as a payment
 * guarantee. The balance line says what the client owes, says "Credit" rather
 * than a negative number when the practice owes them, and says nothing at all
 * when the account is settled — which is the ordinary case, and "Owes $0.00"
 * beside every name is noise that trains people to stop reading the line that
 * matters.
 */

import { afterEach, describe, it, expect, vi, beforeEach } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"

import { PatientSummary } from "../PatientSummary"
import { CHART_DETAILS_KEY } from "../chartDetailsPreference"
import type { PatientResponse } from "@/types/patients"

const mockUsePatientCoverage = vi.fn()
const mockUsePatientBalance = vi.fn()

vi.mock("@/hooks/useCoverage", () => ({
  usePatientCoverage: (...args: unknown[]) => mockUsePatientCoverage(...args),
}))

vi.mock("@/hooks/usePayments", () => ({
  usePatientBalance: (...args: unknown[]) => mockUsePatientBalance(...args),
}))

// The diagnoses and allergies lines have tests of their own (ChartFacts.test.tsx).
vi.mock("@/hooks/usePatients", () => ({
  useUpdateAllergies: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ showToast: vi.fn() }),
}))

// The AI-notes line has tests of its own (AiConsentLine.test.tsx); here it
// only has to be in the header. Its dialog reads the clinician's timezone.
vi.mock("@/hooks/usePreferences", () => ({
  useUserTimeZone: () => "America/New_York",
}))

const mockUseAiConsent = vi.fn()

vi.mock("@/hooks/useAiConsent", () => ({
  useAiConsent: (...args: unknown[]) => mockUseAiConsent(...args),
  useRecordAiConsent: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))

const mockUseImportOrigin = vi.fn()

vi.mock("@/components/settings/import/useImport", () => ({
  useImportOrigin: (...args: unknown[]) => mockUseImportOrigin(...args),
}))

function importedOn(state: "landed" | "updated" | "merged") {
  return {
    data: {
      origin: {
        run_id: "run-7",
        source_system: "simplepractice",
        started_at: "2026-10-17T11:57:00Z",
        // Noon UTC, so the day is the same on every clock the test runs under.
        finished_at: "2026-10-17T12:00:00Z",
        state,
      },
    },
  }
}

function balanceOf(balanceCents: number, outcomeKnown = true) {
  return {
    data: {
      owed_cents: Math.max(balanceCents, 0),
      collected_cents: 0,
      written_off_cents: 0,
      adjusted_cents: 0,
      credited_cents: Math.max(-balanceCents, 0),
      balance_cents: balanceCents,
      outcome_known: outcomeKnown,
      by_visit: [],
    },
  }
}

const PATIENT = {
  id: "patient-1",
  first_name: "Jane",
  last_name: "Roe",
  email: null,
  phone: null,
  date_of_birth: null,
  diagnosis: null,
  status: "active",
  session_count: 0,
  last_session_date: null,
  next_session_date: null,
} as unknown as PatientResponse // the header reads only these fields

function answered(decision: "consented" | "declined") {
  const entry = {
    id: "consent-1",
    decision,
    effective_on: "2026-10-06",
    source: "clinician",
    recorded_by_name: null,
    recorded_at: "2026-10-06T15:00:00Z",
    modality: null,
    client_stated_location: null,
    consented_by: null,
  }
  return { data: { current: entry, history: [entry] } }
}

const toggle = () => screen.getByTestId("chart-details-toggle")
const pinned = () => screen.getByTestId("chart-pinned")

describe("the pinned line and the details card", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    mockUsePatientCoverage.mockReturnValue({ data: null })
    mockUsePatientBalance.mockReturnValue(balanceOf(6200))
    mockUseImportOrigin.mockReturnValue({ data: undefined })
    mockUseAiConsent.mockReturnValue({ data: { current: null, history: [] } })
  })

  it("starts folded to one line: name, status and allergies, with the details closed", () => {
    render(<PatientSummary patient={PATIENT} />)

    const line = within(pinned())
    expect(line.getByRole("heading", { name: "Jane Roe" })).toBeInTheDocument()
    expect(line.getByText("active")).toBeInTheDocument()
    expect(line.getByTestId("chart-allergies")).toHaveTextContent("Allergies:Not recorded")
    expect(toggle()).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByTestId("chart-details")).toBeNull()
    expect(screen.queryByTestId("chart-diagnoses")).toBeNull()
    expect(screen.queryByTestId("chart-balance")).toBeNull()
  })

  it("puts the emergency contact on the line when there is one, and nothing when there is not", () => {
    const { rerender } = render(
      <PatientSummary patient={{ ...PATIENT, emergency_contact: "Sam Roe, 555-0100" }} />,
    )
    expect(within(pinned()).getByTestId("chart-emergency-contact")).toHaveTextContent(
      "Emergency contact: Sam Roe, 555-0100",
    )

    rerender(<PatientSummary patient={{ ...PATIENT, emergency_contact: null }} />)
    expect(screen.queryByTestId("chart-emergency-contact")).toBeNull()
    expect(pinned()).not.toHaveTextContent(/emergency/i)
  })

  it("opens to the full card in one click, the line still in place, and folds again", () => {
    render(<PatientSummary patient={PATIENT} />)

    fireEvent.click(toggle())
    expect(toggle()).toHaveAttribute("aria-expanded", "true")
    const details = screen.getByTestId("chart-details")
    expect(toggle()).toHaveAttribute("aria-controls", details.id)
    expect(within(details).getByTestId("chart-diagnoses")).toHaveTextContent("None recorded")
    expect(within(details).getByText("Total Sessions: 0")).toBeInTheDocument()
    expect(within(details).getByTestId("chart-balance")).toHaveTextContent("Owes $62.00")
    expect(within(pinned()).getByRole("heading", { name: "Jane Roe" })).toBeInTheDocument()
    // The allergies are on the line, so the card does not say them twice.
    expect(screen.getAllByTestId("chart-allergies")).toHaveLength(1)

    fireEvent.click(toggle())
    expect(toggle()).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByTestId("chart-details")).toBeNull()
  })

  it("remembers the choice for the next chart and the next visit", () => {
    const first = render(<PatientSummary patient={PATIENT} />)
    fireEvent.click(toggle())
    first.unmount()

    const second = render(<PatientSummary patient={{ ...PATIENT, id: "patient-2" }} />)
    expect(toggle()).toHaveAttribute("aria-expanded", "true")
    expect(screen.getByTestId("chart-details")).toBeInTheDocument()
    fireEvent.click(toggle())
    second.unmount()

    render(<PatientSummary patient={PATIENT} />)
    expect(toggle()).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByTestId("chart-details")).toBeNull()
  })

  it("puts a declined AI-notes answer on the folded line, and only there", () => {
    mockUseAiConsent.mockReturnValue(answered("declined"))
    render(<PatientSummary patient={PATIENT} />)

    expect(toggle()).toHaveAttribute("aria-expanded", "false")
    expect(within(pinned()).getByTestId("ai-consent-line")).toHaveTextContent(
      "AI notes: declined Oct 6, 2026",
    )

    fireEvent.click(toggle())
    expect(screen.getAllByTestId("ai-consent-line")).toHaveLength(1)
    expect(within(screen.getByTestId("chart-details")).queryByTestId("ai-consent-line")).toBeNull()
  })

  it.each([
    ["agreed", answered("consented")],
    ["not asked yet", { data: { current: null, history: [] } }],
  ])("keeps an AI-notes answer of %s inside the details", (_word, answer) => {
    mockUseAiConsent.mockReturnValue(answer)
    render(<PatientSummary patient={PATIENT} />)

    expect(within(pinned()).queryByTestId("ai-consent-line")).toBeNull()
    fireEvent.click(toggle())
    expect(within(screen.getByTestId("chart-details")).getByTestId("ai-consent-line")).toBeVisible()
    expect(screen.getAllByTestId("ai-consent-line")).toHaveLength(1)
  })

  it("keeps the line pinned to the top while the section scrolls, open or folded", () => {
    render(<PatientSummary patient={PATIENT} />)
    expect(pinned()).toHaveClass("sticky", "-top-6")
    expect(within(pinned()).getByRole("heading", { name: "Jane Roe" })).toBeInTheDocument()

    fireEvent.click(toggle())
    expect(pinned()).toHaveClass("sticky", "-top-6")
    // The card scrolls away under the line; only the line is pinned.
    expect(pinned()).not.toContainElement(screen.getByTestId("chart-details"))
  })

  it("keeps the actions on the line and the rest of the overview behind the fold", () => {
    render(
      <PatientSummary patient={PATIENT} actions={<button>New note</button>}>
        <section aria-label="Tasks" />
      </PatientSummary>,
    )
    expect(within(pinned()).getByRole("button", { name: "New note" })).toBeVisible()
    expect(screen.queryByRole("region", { name: "Tasks" })).toBeNull()

    fireEvent.click(toggle())
    const tasks = screen.getByRole("region", { name: "Tasks" })
    expect(screen.getByTestId("chart-details")).toContainElement(tasks)
    expect(pinned()).not.toContainElement(tasks)
    expect(within(pinned()).getByRole("button", { name: "New note" })).toBeVisible()
  })

  it("starts folded and still opens when the browser keeps no site data", () => {
    const getItem = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    const setItem = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    try {
      render(<PatientSummary patient={PATIENT} />)
      expect(toggle()).toHaveAttribute("aria-expanded", "false")
      fireEvent.click(toggle())
      expect(screen.getByTestId("chart-details")).toBeInTheDocument()
    } finally {
      getItem.mockRestore()
      setItem.mockRestore()
    }
  })
})

describe("PatientSummary", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // These read the details card, so they start with it open.
    window.localStorage.setItem(CHART_DETAILS_KEY, "1")
    mockUsePatientBalance.mockReturnValue({ data: undefined })
    mockUseImportOrigin.mockReturnValue({ data: undefined })
    mockUseAiConsent.mockReturnValue({ data: { current: null, history: [] } })
  })

  describe("a date of birth west of UTC", () => {
    // A stored "1990-05-02" read as UTC midnight is May 1 in New York.
    const ORIGINAL_TZ = process.env.TZ
    beforeEach(() => {
      process.env.TZ = "America/New_York"
    })
    afterEach(() => {
      process.env.TZ = ORIGINAL_TZ
    })

    it("shows the stored date", () => {
      render(<PatientSummary patient={{ ...PATIENT, date_of_birth: "1990-05-02" }} />)

      expect(screen.getByTestId("chart-details")).toHaveTextContent("DOB: 5/2/1990")
    })
  })

  describe("where the client came from", () => {
    /**
     * A client an import brought in says so under the session dates: the
     * system and the day, linking to that import in history. The line names
     * no run and no ledger — those are the machinery, not the fact.
     */
    beforeEach(() => {
      mockUsePatientCoverage.mockReturnValue({ data: null })
    })

    it("names the system and the day, and links to that import", () => {
      mockUseImportOrigin.mockReturnValue(importedOn("landed"))

      render(<PatientSummary patient={PATIENT} />)

      const line = screen.getByTestId("import-origin")
      expect(line).toHaveTextContent("Imported from SimplePractice on October 17, 2026")
      expect(line.textContent).not.toMatch(/run|ledger|record/i)
      expect(screen.getByRole("link", { name: /Imported from SimplePractice/ })).toHaveAttribute(
        "href",
        "/dashboard/settings/import?run=run-7",
      )
    })

    it("reads the same for a client the import was merged into", () => {
      mockUseImportOrigin.mockReturnValue(importedOn("merged"))

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.getByTestId("import-origin")).toHaveTextContent(
        "Imported from SimplePractice on October 17, 2026",
      )
    })

    it("shows nothing for a client added by hand", () => {
      mockUseImportOrigin.mockReturnValue({ data: { origin: null } })

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.queryByTestId("import-origin")).not.toBeInTheDocument()
    })

    it("shows nothing while the answer is still loading", () => {
      mockUseImportOrigin.mockReturnValue({ data: undefined })

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.queryByTestId("import-origin")).not.toBeInTheDocument()
    })
  })

  it("shows the plan's last answer beside the name", () => {
    mockUsePatientCoverage.mockReturnValue({
      data: {
        eligibility: {
          status: "active",
          checked_at: "2026-09-06T15:00:00Z",
          carveout_administrator: null,
          aaa_errors: [],
        },
      },
    })

    render(<PatientSummary patient={PATIENT} />)

    const badge = screen.getByTestId("eligibility-badge")
    expect(badge).toHaveTextContent(/Plan active as of/)
    expect(badge.textContent?.toLowerCase()).not.toContain("covered")
  })

  it("says when the chart still needs a full name", () => {
    mockUsePatientCoverage.mockReturnValue({ data: null })

    const { rerender } = render(
      <PatientSummary patient={{ ...PATIENT, first_name: "K.M.", last_name: "", needs_name: true }} />
    )
    expect(screen.getByTestId("needs-name")).toHaveTextContent("Needs full name")

    rerender(<PatientSummary patient={{ ...PATIENT, needs_name: false }} />)
    expect(screen.queryByTestId("needs-name")).not.toBeInTheDocument()
  })

  it("shows the client's answer about AI notes beside the name", () => {
    mockUsePatientCoverage.mockReturnValue({ data: null })

    render(<PatientSummary patient={PATIENT} />)

    expect(screen.getByTestId("ai-consent-line")).toHaveTextContent("AI notes: not asked yet")
  })

  it("shows a not-yet-checked badge for a plan with no answer", () => {
    mockUsePatientCoverage.mockReturnValue({ data: { eligibility: null } })

    render(<PatientSummary patient={PATIENT} />)

    expect(screen.getByTestId("eligibility-badge")).toHaveTextContent("Plan not yet checked")
  })

  it("shows nothing when there is no plan on file", () => {
    mockUsePatientCoverage.mockReturnValue({ data: null })

    render(<PatientSummary patient={PATIENT} />)

    expect(screen.queryByTestId("eligibility-badge")).not.toBeInTheDocument()
  })

  describe("the balance line", () => {
    beforeEach(() => {
      mockUsePatientCoverage.mockReturnValue({ data: null })
    })

    it("says what the client owes", () => {
      mockUsePatientBalance.mockReturnValue(balanceOf(6200))

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.getByTestId("chart-balance")).toHaveTextContent("Owes $62.00")
    })

    it("says Credit rather than a negative number when the practice owes", () => {
      mockUsePatientBalance.mockReturnValue(balanceOf(-1000))

      render(<PatientSummary patient={PATIENT} />)

      const badge = screen.getByTestId("chart-balance")
      expect(badge).toHaveTextContent("Credit $10.00")
      expect(badge).not.toHaveTextContent("-$")
    })

    it("shows no line at all when the account is settled", () => {
      mockUsePatientBalance.mockReturnValue(balanceOf(0))

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.queryByTestId("chart-balance")).not.toBeInTheDocument()
    })

    it("shows no line while the balance is still loading", () => {
      mockUsePatientBalance.mockReturnValue({ data: undefined })

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.queryByTestId("chart-balance")).not.toBeInTheDocument()
    })
  })

  describe("when the payer settles somewhere else", () => {
    /**
     * This client's plan pays a billing service, so their share of a visit
     * never becomes a row here. The total is a floor, and the header has to
     * say which of the two it is showing.
     */
    it("says a figure is only the least they owe", () => {
      mockUsePatientBalance.mockReturnValue(balanceOf(6200, false))

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.getByTestId("chart-balance")).toHaveTextContent(
        "Owes at least $62.00",
      )
    })

    it("breaks its own silence rule at zero", () => {
      // Everywhere else a zero balance shows nothing, because a settled
      // client is the ordinary case. Here zero means we were never told —
      // and silence would be indistinguishable from settled.
      mockUsePatientBalance.mockReturnValue(balanceOf(0, false))

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.getByTestId("chart-balance")).toHaveTextContent(
        "Balance tracked elsewhere",
      )
    })

    it("still states a credit plainly", () => {
      // Money the practice took is money it took; no missing remittance
      // makes a refund it owes any less owed.
      mockUsePatientBalance.mockReturnValue(balanceOf(-1000, false))

      render(<PatientSummary patient={PATIENT} />)

      expect(screen.getByTestId("chart-balance")).toHaveTextContent("Credit $10.00")
    })
  })
})
