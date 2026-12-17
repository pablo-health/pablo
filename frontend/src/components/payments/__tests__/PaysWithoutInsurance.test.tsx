// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The "Pays without insurance" control, over fakes of the patient and intake
 * review routes that keep the flag as the server would.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { ReactNode } from "react"

import { PaysWithoutInsurance } from "../PaysWithoutInsurance"
import * as intakeApi from "@/lib/api/intakeReview"
import * as patientsApi from "@/lib/api/patients"
import type { IntakeAssignment, IntakeReview } from "@/lib/api/intakeReview"
import type { PatientResponse } from "@/types/patients"

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ user: null, loading: false, getIdToken: async () => null }),
}))
vi.mock("@/lib/api/patients", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/patients")>()),
  getPatient: vi.fn(),
  updatePatient: vi.fn(),
}))
vi.mock("@/lib/api/intakeReview", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/intakeReview")>()),
  listIntakeAssignments: vi.fn(),
  getIntakeReview: vi.fn(),
}))

let stored: Partial<PatientResponse>

function assignment(id: string, submitted_at: string | null, status = "submitted"): IntakeAssignment {
  return {
    id,
    version_id: `v-${id}`,
    packet_name: "New client forms",
    version: 1,
    status: status as IntakeAssignment["status"],
    assigned_at: "2026-11-28T15:00:00Z",
    submitted_at,
    receipt_code: null,
    progress: { complete: true, missing: [] },
  }
}

function review(items: { item_type: string; value: Record<string, unknown> | null }[]): IntakeReview {
  return {
    items: items.map((item, position) => ({
      id: `i${position}`,
      key: `k${position}`,
      position,
      required: false,
      label: null,
      help_text: null,
      config: {},
      provenance: "patient",
      superseded_count: 0,
      ...item,
    })),
  } as unknown as IntakeReview
}

/** Forms a1 (newest, no payment question), a2 (answered `key`) and a3 (still open). */
function intakeAnswered(key: string) {
  vi.mocked(intakeApi.listIntakeAssignments).mockResolvedValue([
    assignment("a3", null, "in_progress"),
    assignment("a2", "2026-12-01T15:00:00Z", "accepted"),
    assignment("a1", "2026-12-05T15:00:00Z"),
  ])
  vi.mocked(intakeApi.getIntakeReview).mockImplementation(async (_p, id) =>
    id === "a2"
      ? review([{ item_type: "payment_method", value: { key } }])
      : review([{ item_type: "free_text", value: { text: "hi" } }]),
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  stored = { id: "p1", pays_without_insurance: null }
  vi.mocked(patientsApi.getPatient).mockImplementation(async () => ({ ...stored }) as PatientResponse)
  vi.mocked(patientsApi.updatePatient).mockImplementation(async (_id, data) => {
    stored = { ...stored, ...data }
    return { ...stored } as PatientResponse
  })
  vi.mocked(intakeApi.listIntakeAssignments).mockResolvedValue([])
})

function renderControl() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return render(<PaysWithoutInsurance patientId="p1" />, { wrapper })
}

const box = () => screen.findByRole("checkbox", { name: "Pays without insurance" })

describe("PaysWithoutInsurance", () => {
  it("shows the client's intake answer and where it came from", async () => {
    stored.pays_without_insurance = true
    intakeAnswered("self_pay")
    renderControl()

    expect(await box()).toBeChecked()
    expect(await screen.findByText("From the intake form, Dec 1.")).toBeInTheDocument()
    expect(intakeApi.getIntakeReview).not.toHaveBeenCalledWith("p1", "a3", undefined)
  })

  it("says what the client chose when the clinician has since changed it", async () => {
    stored.pays_without_insurance = false
    intakeAnswered("self_pay")
    renderControl()

    expect(await box()).not.toBeChecked()
    expect(
      await screen.findByText("On the intake form, Dec 1, the client chose to pay without insurance."),
    ).toBeInTheDocument()
  })

  it("names insurance when that was the intake answer and the flag says otherwise", async () => {
    stored.pays_without_insurance = true
    intakeAnswered("insurance")
    renderControl()

    expect(
      await screen.findByText("On the intake form, Dec 1, the client chose insurance."),
    ).toBeInTheDocument()
  })

  it("takes the newest form's answer when two forms asked", async () => {
    stored.pays_without_insurance = false
    vi.mocked(intakeApi.listIntakeAssignments).mockResolvedValue([
      assignment("a2", "2026-12-01T15:00:00Z"),
      assignment("a1", "2026-12-05T15:00:00Z"),
    ])
    vi.mocked(intakeApi.getIntakeReview).mockImplementation(async (_p, id) =>
      review([{ item_type: "payment_method", value: { key: id === "a1" ? "insurance" : "self_pay" } }]),
    )
    renderControl()

    expect(await screen.findByText("From the intake form, Dec 5.")).toBeInTheDocument()
  })

  it("reads no forms while nothing has been answered", async () => {
    renderControl()
    expect(await box()).not.toBeChecked()
    expect(intakeApi.listIntakeAssignments).not.toHaveBeenCalled()
    expect(screen.queryByText(/intake form/)).not.toBeInTheDocument()
  })

  it("saves a change and shows it after reloading the client", async () => {
    stored.pays_without_insurance = false
    renderControl()
    await userEvent.click(await box())

    expect(patientsApi.updatePatient).toHaveBeenCalledWith(
      "p1",
      { pays_without_insurance: true },
      undefined,
    )
    expect(await screen.findByRole("status")).toHaveTextContent("Saved")
    await waitFor(() => expect(patientsApi.getPatient).toHaveBeenCalledTimes(2))
    expect(await box()).toBeChecked()
  })

  it("says so when the save is refused, and keeps the saved answer", async () => {
    stored.pays_without_insurance = false
    vi.mocked(patientsApi.updatePatient).mockRejectedValue(new Error("403"))
    renderControl()
    await userEvent.click(await box())

    expect(await screen.findByRole("alert")).toHaveTextContent("That could not be saved.")
    await waitFor(() => expect(screen.getByRole("checkbox")).not.toBeChecked())
  })

  it("is read-only for a role that may not change rates", async () => {
    stored = { id: "p1", pays_without_insurance: true, abilities: ["view_rates"] }
    renderControl()
    expect(await box()).toBeDisabled()
  })
})
