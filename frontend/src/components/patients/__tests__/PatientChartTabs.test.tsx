// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * PatientChartTabs tests (PABLO-6x5.2 shell + PABLO-6x5.4 notes preview)
 *
 * Covers the default tab, tab switching, the count badges wired to the
 * list hooks, and the Notes-tab preview: 3-most-recent rows with type and
 * draft/finalized badges, click-through routing, and the empty state; and
 * the Billing tab, which holds Balance, Payments and Insurance as sections
 * and still answers links that name them as tabs.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { PatientChartTabs } from "../PatientChartTabs"
import { ToastProvider } from "@/components/ui/Toast"
import { createMockNote } from "@/test/factories"
import * as notesApi from "@/lib/api/notes"
import * as documentsApi from "@/lib/api/patientDocuments"
import * as noteTypesApi from "@/lib/api/noteTypes"
import * as paymentsApi from "@/lib/api/payments"
import * as coverageApi from "@/lib/api/coverage"
import * as sessionsApi from "@/lib/api/sessions"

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
const claimsWork = vi.hoisted(() => ({ shows: undefined as boolean | undefined, files: true }))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => claimsWork.shows }))
vi.mock("@/components/billing/billingSlots.extensions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/billing/billingSlots.extensions")>()),
  useFilesClaims: () => claimsWork.files,
}))
vi.mock("@/lib/api/sessions")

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

describe("PatientChartTabs", () => {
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
    render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })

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
    render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })

    await waitFor(() =>
      expect(screen.getAllByTestId("only-you-badge")).toHaveLength(1),
    )
    const row = screen.getByTestId("only-you-badge").closest("li")
    expect(row).not.toBeNull()
    expect(within(row as HTMLElement).getByText("psychotherapy")).toBeInTheDocument()
  })

  it("defaults to the Notes tab and previews recent notes", async () => {
    render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })

    const notesTab = screen.getByRole("tab", { name: /notes/i })
    expect(notesTab).toHaveAttribute("data-state", "active")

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
    render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })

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
    render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })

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
    const { rerender } = render(<PatientChartTabs patientId="p1" />, {
      wrapper: createWrapper(),
    })
    const panel = screen.getByRole("tabpanel")

    expect(screen.queryByText(/no notes yet/i)).not.toBeInTheDocument()
    expect(
      within(panel).queryByRole("button", { name: /new note/i }),
    ).not.toBeInTheDocument()
    expect(notesApi.listNotesForPatient).not.toHaveBeenCalled()

    authLoading = false
    rerender(<PatientChartTabs patientId="p1" />)

    expect(await screen.findByText(/no notes yet/i)).toBeInTheDocument()
    expect(
      within(panel).getByRole("button", { name: /new note/i }),
    ).toBeInTheDocument()
  })

  it("switches to the Documents tab and mounts the documents panel", async () => {
    const user = userEvent.setup()
    render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })

    await user.click(screen.getByRole("tab", { name: /documents/i }))

    expect(screen.getByRole("tab", { name: /documents/i })).toHaveAttribute(
      "data-state",
      "active",
    )
    // PatientDocuments renders its upload control; the mocked list is
    // empty so it falls through to the empty state.
    expect(
      screen.getByRole("button", { name: /upload document/i }),
    ).toBeInTheDocument()
    expect(screen.getByText(/no documents uploaded yet/i)).toBeInTheDocument()
  })

  it("shows count badges sourced from the list hooks", async () => {
    render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })

    const notesTab = screen.getByRole("tab", { name: /notes/i })
    const documentsTab = screen.getByRole("tab", { name: /documents/i })
    await waitFor(() => {
      expect(within(notesTab).getByText("2")).toBeInTheDocument()
      expect(within(documentsTab).getByText("1")).toBeInTheDocument()
    })
  })

  it("puts balance, rate, payments and insurance under one Billing tab", async () => {
    const user = userEvent.setup()
    render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })

    for (const gone of [/^payments/i, /^balance/i, /^insurance/i]) {
      expect(screen.queryByRole("tab", { name: gone })).not.toBeInTheDocument()
    }
    await user.click(screen.getByRole("tab", { name: /billing/i }))

    const panel = screen.getByRole("tabpanel")
    const sections = within(panel)
      .getAllByRole("region")
      .map((region) => region.id)
    expect(sections).toEqual([
      "billing-balance",
      "billing-rate",
      "billing-payments",
      "billing-insurance",
    ])
    for (const name of ["Balance", "Rate", "Payments", "Insurance"]) {
      expect(within(panel).getByRole("region", { name })).toBeInTheDocument()
    }
  })

  describe("the Insurance section", () => {
    afterEach(() => {
      claimsWork.shows = undefined
      claimsWork.files = true
    })

    const sectionsOnBilling = async () => {
      const user = userEvent.setup()
      render(<PatientChartTabs patientId="p1" />, { wrapper: createWrapper() })
      await user.click(screen.getByRole("tab", { name: /billing/i }))
      return within(screen.getByRole("tabpanel"))
        .getAllByRole("region")
        .map((region) => region.id)
    }

    it("is left out for a practice that answered self-pay only", async () => {
      claimsWork.shows = false
      expect(await sectionsOnBilling()).toEqual([
        "billing-balance",
        "billing-rate",
        "billing-payments",
      ])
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

  describe("links to the tabs Billing replaced", () => {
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

    it.each(["balance", "payments", "insurance"])(
      "opens ?tab=%s on Billing, scrolled to that section",
      (section) => {
        render(<PatientChartTabs patientId="p1" initialTab={section} />, {
          wrapper: createWrapper(),
        })

        expect(screen.getByRole("tab", { name: /billing/i })).toHaveAttribute(
          "data-state",
          "active",
        )
        expect(scrolledTo).toEqual([`billing-${section}`])
      },
    )

    it("opens ?tab=billing at the top", () => {
      render(<PatientChartTabs patientId="p1" initialTab="billing" />, {
        wrapper: createWrapper(),
      })

      expect(screen.getByRole("tab", { name: /billing/i })).toHaveAttribute(
        "data-state",
        "active",
      )
      expect(scrolledTo).toEqual([])
    })
  })
})
