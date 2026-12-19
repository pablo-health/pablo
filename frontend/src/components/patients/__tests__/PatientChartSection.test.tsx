// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The open section of a client's chart: which one `?tab=` opens, the Notes
 * preview (recent rows, routing, the empty state), and Billing, which holds
 * Balance, Rate, Payments, Insurance and Estimate and answers links that name them.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { PatientChartSection } from "../PatientChartSection"
import { CHART_SECTIONS, type ChartSectionKey } from "../chartSections"
import { ToastProvider } from "@/components/ui/Toast"
import { createMockNote } from "@/test/factories"
import * as notesApi from "@/lib/api/notes"
import * as documentsApi from "@/lib/api/patientDocuments"
import * as noteTypesApi from "@/lib/api/noteTypes"
import * as paymentsApi from "@/lib/api/payments"
import * as coverageApi from "@/lib/api/coverage"
import * as sessionsApi from "@/lib/api/sessions"
import * as patientsApi from "@/lib/api/patients"
import type { PatientResponse } from "@/types/patients"

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
}))
let authLoading = false
vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ user: null, loading: authLoading, getIdToken: async () => null }),
}))
vi.mock("@/lib/api/notes")
vi.mock("@/lib/api/patientDocuments")
vi.mock("@/lib/api/noteTypes")
vi.mock("@/lib/api/payments", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/payments")>()),
  listCharges: vi.fn(),
  fetchCardOnFile: vi.fn(),
  fetchChargeAmount: vi.fn(),
  fetchPatientBalance: vi.fn(),
}))
vi.mock("@/lib/api/coverage")
vi.mock("@/lib/api/patients", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/patients")>()),
  getPatient: vi.fn(),
}))
const claimsWork = vi.hoisted(() => ({ shows: undefined as boolean | undefined, files: true }))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => claimsWork.shows }))
vi.mock("@/components/billing/billingSlots.extensions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/billing/billingSlots.extensions")>()),
  useFilesClaims: () => claimsWork.files,
}))
vi.mock("@/lib/api/sessions")
vi.mock("@/components/patients/PatientChartExtras", () => ({
  PatientChartExtras: ({ section }: { section: string }) => (
    <p data-testid="chart-extras">{section}</p>
  ),
}))
// Sections whose component this file does not otherwise exercise render a stub
// naming the component, so the table below can tell which one a key mounted.
vi.mock("@/components/patients/IntakeCard", () => ({
  IntakeCard: () => <p data-testid="IntakeCard" />,
}))
vi.mock("@/components/outcomeMeasures/OutcomeMeasuresTab", () => ({
  OutcomeMeasuresTab: () => <p data-testid="OutcomeMeasuresTab" />,
}))
vi.mock("@/components/payments/EstimateSection", () => ({
  EstimateSection: ({ selfPay }: { selfPay: boolean }) => (
    <p data-testid="EstimateSection">{selfPay ? "self-pay" : "insurance"}</p>
  ),
}))
vi.mock("@/components/payments/PaysWithoutInsurance", () => ({
  PaysWithoutInsurance: () => <p data-testid="PaysWithoutInsurance" />,
}))
vi.mock("@/components/homework/HomeworkTab", () => ({
  HomeworkTab: () => <p data-testid="HomeworkTab" />,
}))
vi.mock("@/components/problems/ProblemListTab", () => ({
  ProblemListTab: () => <p data-testid="ProblemListTab" />,
}))
vi.mock("@/components/chartHistory/ChartHistoryTab", () => ({
  ChartHistoryTab: () => <p data-testid="ChartHistoryTab" />,
}))
vi.mock("@/components/diagnoses/DiagnosesTab", () => ({
  DiagnosesTab: () => <p data-testid="DiagnosesTab" />,
}))
vi.mock("@/components/medications/MedicationsTab", () => ({
  MedicationsTab: () => <p data-testid="MedicationsTab" />,
}))
vi.mock("@/components/patients/chartSections.extensions", async () => {
  const { Bell } = await import("lucide-react")
  return {
    chartSectionExtensions: [
      { key: "contact", label: "Contact", icon: Bell, group: "Intake & documents" },
    ],
  }
})

const createWrapper = () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>
      <ToastProvider>{children}</ToastProvider>
    </QueryClientProvider>
  )
  Wrapper.displayName = "ChartTabsWrapper"
  return Wrapper
}

describe("PatientChartSection", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    authLoading = false
    // The notes tab also asks for the chart's recently deleted sessions.
    vi.mocked(sessionsApi.listSessions).mockResolvedValue({
      data: [],
      total: 0,
      page: 1,
      page_size: 0,
    })
    vi.mocked(notesApi.listNotesForPatient).mockResolvedValue({
      data: [
        createMockNote({
          id: "n1",
          note_type: "soap",
          session_id: "s1",
          finalized_at: "2024-02-01T10:00:00Z",
        }),
        createMockNote({
          id: "n2",
          note_type: "narrative",
          session_id: null,
          finalized_at: null,
        }),
      ],
      total: 2,
    })
    vi.mocked(documentsApi.listPatientDocuments).mockResolvedValue({
      data: [],
      total: 1,
    })
    // An empty catalog: labels fall back to the raw key.
    vi.mocked(noteTypesApi.listNoteTypes).mockResolvedValue({ note_types: [] })
    vi.mocked(paymentsApi.listCharges).mockResolvedValue([])
    vi.mocked(paymentsApi.fetchCardOnFile).mockResolvedValue(null)
    vi.mocked(paymentsApi.fetchChargeAmount).mockResolvedValue({
      amount_cents: null,
      currency: "usd",
      application_fee_bps: 0,
      application_fee_cents: null,
    })
    vi.mocked(paymentsApi.fetchPatientBalance).mockResolvedValue({
      owed_cents: 0,
      collected_cents: 0,
      written_off_cents: 0,
      adjusted_cents: 0,
      credited_cents: 0,
      balance_cents: 0,
      outcome_known: true,
      by_visit: [],
    })
    vi.mocked(coverageApi.fetchCoverage).mockResolvedValue(null)
  })

  it("labels a note with its type's catalog name", async () => {
    vi.mocked(noteTypesApi.listNoteTypes).mockResolvedValue({
      note_types: [
        {
          key: "dap",
          label: "DAP",
          description: "",
          tier: "extension",
          context: "session",
          sections: [],
          inputs: [],
          version: null,
        },
      ],
    })
    vi.mocked(notesApi.listNotesForPatient).mockResolvedValue({
      data: [createMockNote({ id: "n3", note_type: "dap", session_id: null })],
      total: 1,
    })
    render(<PatientChartSection patientId="p1" />, { wrapper: createWrapper() })

    expect(await screen.findByText("DAP")).toBeInTheDocument()
    expect(screen.queryByText("dap")).not.toBeInTheDocument()
  })

  it("marks a restricted note as the author's alone, and no other", async () => {
    vi.mocked(notesApi.listNotesForPatient).mockResolvedValue({
      data: [
        createMockNote({ id: "n1", note_type: "soap", session_id: "s1" }),
        createMockNote({
          id: "n4",
          note_type: "psychotherapy",
          session_id: null,
          restricted: true,
        }),
      ],
      total: 2,
    })
    render(<PatientChartSection patientId="p1" />, { wrapper: createWrapper() })

    await waitFor(() =>
      expect(screen.getAllByTestId("only-you-badge")).toHaveLength(1),
    )
    const row = screen.getByTestId("only-you-badge").closest("li")
    expect(row).not.toBeNull()
    expect(within(row as HTMLElement).getByText("psychotherapy")).toBeInTheDocument()
  })

  it("opens on Notes and previews recent notes", async () => {
    render(<PatientChartSection patientId="p1" />, { wrapper: createWrapper() })

    expect(screen.getByRole("heading", { level: 2, name: "Notes" })).toBeInTheDocument()

    await waitFor(() => {
      expect(screen.getByText("soap")).toBeInTheDocument()
    })
    expect(screen.getByText("narrative")).toBeInTheDocument()
    expect(screen.getByText("Signed")).toBeInTheDocument()
    expect(screen.getByText("Ready to sign")).toBeInTheDocument()
    expect(
      screen.getByRole("link", { name: /view all notes/i }),
    ).toHaveAttribute("href", "/dashboard/patients/p1/notes")
  })

  it("routes session notes to the session and standalone notes to their edit page", async () => {
    render(<PatientChartSection patientId="p1" />, { wrapper: createWrapper() })

    const soapRow = await screen.findByText("soap")
    expect(soapRow.closest("a")).toHaveAttribute(
      "href",
      "/dashboard/sessions/s1",
    )
    expect(screen.getByText("narrative").closest("a")).toHaveAttribute(
      "href",
      "/dashboard/patients/p1/notes/n2",
    )
  })

  it("shows an empty state when the patient has no notes", async () => {
    vi.mocked(notesApi.listNotesForPatient).mockResolvedValue({
      data: [],
      total: 0,
    })
    render(<PatientChartSection patientId="p1" />, { wrapper: createWrapper() })

    await waitFor(() => {
      expect(screen.getByText(/no notes yet/i)).toBeInTheDocument()
    })
  })

  it("waits for sign-in before saying there are no notes", async () => {
    // While sign-in resolves the notes query is disabled: no data, not
    // loading. The empty state (and its New note button) must not show
    // then, or it is replaced by the skeleton once the fetch starts and a
    // New note dialog opened in between closes under the clinician.
    vi.mocked(notesApi.listNotesForPatient).mockResolvedValue({
      data: [],
      total: 0,
    })
    authLoading = true
    const { rerender } = render(<PatientChartSection patientId="p1" />, {
      wrapper: createWrapper(),
    })
    const panel = screen.getByRole("region", { name: "Notes" })

    expect(screen.queryByText(/no notes yet/i)).not.toBeInTheDocument()
    expect(
      within(panel).queryByRole("button", { name: /new note/i }),
    ).not.toBeInTheDocument()
    expect(notesApi.listNotesForPatient).not.toHaveBeenCalled()

    authLoading = false
    rerender(<PatientChartSection patientId="p1" />)

    expect(await screen.findByText(/no notes yet/i)).toBeInTheDocument()
    expect(
      within(panel).getByRole("button", { name: /new note/i }),
    ).toBeInTheDocument()
  })

  it("opens ?tab=documents on the documents panel and nothing else", () => {
    render(<PatientChartSection patientId="p1" tab="documents" />, { wrapper: createWrapper() })

    expect(screen.getByRole("heading", { level: 2, name: "Documents" })).toBeInTheDocument()
    // PatientDocuments renders its upload control; the mocked list is
    // empty so it falls through to the empty state.
    expect(
      screen.getByRole("button", { name: /upload document/i }),
    ).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: /view all notes/i })).not.toBeInTheDocument()
  })

  it("has no tab row: the sidebar's chart menu moves between sections", () => {
    render(<PatientChartSection patientId="p1" />, { wrapper: createWrapper() })
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument()
  })

  it("puts balance, rate, payments and insurance under one Billing section", () => {
    render(<PatientChartSection patientId="p1" tab="billing" />, { wrapper: createWrapper() })

    const panel = screen.getByRole("region", { name: "Billing" })
    const sections = within(panel)
      .getAllByRole("region")
      .map((region) => region.id)
    expect(sections).toEqual([
      "billing-balance",
      "billing-rate",
      "billing-payments",
      "billing-insurance",
      "billing-estimate",
    ])
    for (const name of ["Balance", "Rate", "Payments", "Insurance", "Estimate"]) {
      expect(within(panel).getByRole("region", { name })).toBeInTheDocument()
    }
  })

  it("puts Estimate first for a client who pays without insurance", async () => {
    vi.mocked(patientsApi.getPatient).mockResolvedValue({
      id: "p1",
      pays_without_insurance: true,
    } as unknown as PatientResponse)
    render(<PatientChartSection patientId="p1" tab="billing" />, { wrapper: createWrapper() })

    const panel = screen.getByRole("region", { name: "Billing" })
    await waitFor(() =>
      expect(within(panel).getAllByRole("region").map((region) => region.id)).toEqual([
        "billing-estimate",
        "billing-balance",
        "billing-rate",
        "billing-payments",
        "billing-insurance",
      ]),
    )
    expect(screen.getByTestId("EstimateSection")).toHaveTextContent("self-pay")
  })

  it("keeps Estimate last for a client on insurance", async () => {
    vi.mocked(patientsApi.getPatient).mockResolvedValue({
      id: "p1",
      pays_without_insurance: false,
    } as unknown as PatientResponse)
    render(<PatientChartSection patientId="p1" tab="billing" />, { wrapper: createWrapper() })

    const panel = screen.getByRole("region", { name: "Billing" })
    await waitFor(() => expect(patientsApi.getPatient).toHaveBeenCalled())
    expect(within(panel).getAllByRole("region").map((region) => region.id).at(-1)).toBe(
      "billing-estimate",
    )
  })

  it("leaves out Balance, Rate and the charges for a role that does not show amounts", async () => {
    vi.mocked(patientsApi.getPatient).mockResolvedValue({
      id: "p1",
      abilities: ["edit_own_note"],
    } as unknown as PatientResponse)
    render(<PatientChartSection patientId="p1" tab="billing" />, { wrapper: createWrapper() })

    const panel = screen.getByRole("region", { name: "Billing" })
    await waitFor(() =>
      expect(within(panel).getAllByRole("region").map((region) => region.id)).toEqual([
        "billing-payments",
        "billing-insurance",
      ]),
    )
    expect(within(panel).queryByText("Charges")).not.toBeInTheDocument()
    expect(screen.queryByTestId("PaysWithoutInsurance")).not.toBeInTheDocument()
    expect(paymentsApi.fetchPatientBalance).not.toHaveBeenCalled()
    expect(paymentsApi.listCharges).not.toHaveBeenCalled()
  })

  describe("the Insurance section", () => {
    afterEach(() => {
      claimsWork.shows = undefined
      claimsWork.files = true
    })

    const sectionsOnBilling = async () => {
      render(<PatientChartSection patientId="p1" tab="billing" />, { wrapper: createWrapper() })
      return within(screen.getByRole("region", { name: "Billing" }))
        .getAllByRole("region")
        .map((region) => region.id)
    }

    it("is left out for a practice that answered self-pay only", async () => {
      claimsWork.shows = false
      expect(await sectionsOnBilling()).toEqual([
        "billing-balance",
        "billing-rate",
        "billing-payments",
        "billing-estimate",
      ])
    })

    it("carries the pays-without-insurance control beside coverage", async () => {
      await sectionsOnBilling()
      const insurance = screen.getByRole("region", { name: "Insurance" })
      expect(within(insurance).getByTestId("PaysWithoutInsurance")).toBeInTheDocument()
      expect(screen.getAllByTestId("PaysWithoutInsurance")).toHaveLength(1)
    })

    it("puts the control under the rate when the Insurance section is left out", async () => {
      claimsWork.shows = false
      await sectionsOnBilling()
      const rate = screen.getByRole("region", { name: "Rate" })
      expect(within(rate).getByTestId("PaysWithoutInsurance")).toBeInTheDocument()
      expect(screen.getAllByTestId("PaysWithoutInsurance")).toHaveLength(1)
    })

    it("stays for a practice that files no claims, as before", async () => {
      claimsWork.shows = false
      claimsWork.files = false
      expect(await sectionsOnBilling()).toContain("billing-insurance")
    })

    it("stays for a practice that does claims work", async () => {
      claimsWork.shows = true
      expect(await sectionsOnBilling()).toContain("billing-insurance")
    })
  })

  it("starts a newly chosen section at its top", () => {
    const main = document.createElement("main")
    main.id = "main-content"
    main.scrollTo = vi.fn() as typeof main.scrollTo
    document.body.appendChild(main)
    try {
      const { rerender } = render(<PatientChartSection patientId="p1" tab="problems" />, {
        wrapper: createWrapper(),
      })
      vi.mocked(main.scrollTo).mockClear()

      rerender(<PatientChartSection patientId="p1" tab="medications" />)
      expect(main.scrollTo).toHaveBeenCalledWith({ top: 0 })
    } finally {
      main.remove()
    }
  })

  describe("links to the sections Billing replaced", () => {
    const scrolledTo: string[] = []

    beforeEach(() => {
      scrolledTo.length = 0
      // jsdom has no scrollIntoView of its own.
      Element.prototype.scrollIntoView = function (this: Element) {
        scrolledTo.push(this.id)
      }
    })

    afterEach(() => {
      delete (Element.prototype as Partial<Element>).scrollIntoView
    })

    it.each(["balance", "rate", "payments", "insurance", "estimate"])(
      "opens ?tab=%s on Billing, scrolled to that section",
      (section) => {
        render(<PatientChartSection patientId="p1" tab={section} />, {
          wrapper: createWrapper(),
        })

        expect(screen.getByRole("heading", { level: 2, name: "Billing" })).toBeInTheDocument()
        expect(scrolledTo).toEqual([`billing-${section}`])
      },
    )

    it("opens ?tab=billing at the top", () => {
      render(<PatientChartSection patientId="p1" tab="billing" />, {
        wrapper: createWrapper(),
      })

      expect(screen.getByRole("heading", { level: 2, name: "Billing" })).toBeInTheDocument()
      expect(scrolledTo).toEqual([])
    })
  })

  it.each([
    [undefined, "notes"],
    ["medications", "medications"],
    ["insurance", "billing"],
    ["contact", "contact"],
  ])("tells the extension slot that ?tab=%s opened %s", (tab, section) => {
    render(<PatientChartSection patientId="p1" tab={tab} />, { wrapper: createWrapper() })
    expect(screen.getByTestId("chart-extras")).toHaveTextContent(section)
  })

  it("opens a section a deployment added, under its own heading", () => {
    render(<PatientChartSection patientId="p1" tab="contact" />, { wrapper: createWrapper() })
    expect(screen.getByRole("heading", { level: 2, name: "Contact" })).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: /view all notes/i })).not.toBeInTheDocument()
  })

  describe("renders each section's own component", () => {
    // What only that section's component puts on the page. A key missing here
    // (one a deployment added) renders none of them.
    const MARKERS: Record<string, () => HTMLElement | null> = {
      notes: () => screen.queryByRole("link", { name: /view all notes/i }),
      documents: () => screen.queryByRole("button", { name: /upload document/i }),
      billing: () => screen.queryByRole("region", { name: "Payments" }),
      intake: () => screen.queryByTestId("IntakeCard"),
      measures: () => screen.queryByTestId("OutcomeMeasuresTab"),
      homework: () => screen.queryByTestId("HomeworkTab"),
      problems: () => screen.queryByTestId("ProblemListTab"),
      history: () => screen.queryByTestId("ChartHistoryTab"),
      diagnoses: () => screen.queryByTestId("DiagnosesTab"),
      medications: () => screen.queryByTestId("MedicationsTab"),
    }

    it("has a marker for every base section", () => {
      const added = "contact" // the deployment section mocked above
      expect(Object.keys(MARKERS).sort()).toEqual(
        Object.keys(CHART_SECTIONS).filter((key) => key !== added).sort(),
      )
    })

    it.each(Object.keys(CHART_SECTIONS) as ChartSectionKey[])("?tab=%s", async (key) => {
      render(<PatientChartSection patientId="p1" tab={key} />, { wrapper: createWrapper() })
      // A key with no marker (contact) never waits, so check Notes by its query, not its link.
      if (key !== "notes") expect(notesApi.listNotesForPatient).not.toHaveBeenCalled()

      const own = MARKERS[key]
      if (own) await waitFor(() => expect(own()).toBeInTheDocument())
      for (const [other, marker] of Object.entries(MARKERS)) {
        if (other !== key) expect(marker(), `${other} under ?tab=${key}`).toBeNull()
      }
    })
  })
})
