// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * ClientRateSection tests: the fee that applies, and setting and clearing a
 * client's own rate and sliding-scale note.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"

import { ClientRateSection } from "../ClientRateSection"
import type { PatientResponse } from "@/types/patients"

const mockUpdatePatient = vi.fn()
const mockPatient = vi.fn()
const mockAppointmentTypes = vi.fn()

vi.mock("@/hooks/usePatients", async (importOriginal) => ({
  allows: (await importOriginal<typeof import("@/hooks/usePatients")>()).allows,
  usePatient: () => mockPatient(),
  useUpdatePatient: () => ({ mutateAsync: mockUpdatePatient, isPending: false }),
}))

vi.mock("@/hooks/useAppointmentTypes", () => ({
  useAppointmentTypes: () => mockAppointmentTypes(),
}))

function setup(fields: Partial<PatientResponse> = {}) {
  mockPatient.mockReturnValue({
    data: { id: "patient-1", rate_cents: null, sliding_scale_note: null, ...fields },
  })
  const client = new QueryClient()
  const tree = () => (
    <QueryClientProvider client={client}>
      <ClientRateSection patientId="patient-1" />
    </QueryClientProvider>
  )
  const { rerender } = render(tree())
  // What a cache update does for the real usePatient.
  return { refetch: () => rerender(tree()) }
}

const amount = () => screen.getByLabelText(/pays$/)
const save = () => screen.getByRole("button", { name: "Save rate" })

describe("ClientRateSection", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUpdatePatient.mockResolvedValue({})
    mockAppointmentTypes.mockReturnValue({
      data: {
        data: [
          { id: "t1", name: "Individual session", default_fee_cents: 15000 },
          { id: "t2", name: "Consultation", default_fee_cents: null },
        ],
      },
    })
  })

  it("shows the appointment type's fee when the client has no rate of their own", () => {
    setup()

    expect(screen.getByText("Individual session: $150.00")).toBeInTheDocument()
    expect(screen.queryByText(/Consultation/)).not.toBeInTheDocument()
    expect(amount()).toHaveValue("")
    expect(save()).toBeDisabled()
  })

  it("shows the client's own rate when one is set", () => {
    setup({ rate_cents: 9000, sliding_scale_note: "Reduced while studying" })

    expect(screen.getByText(/own rate applies: \$90\.00 per session/)).toBeInTheDocument()
    expect(amount()).toHaveValue("90.00")
    expect(screen.getByLabelText("Sliding-scale note")).toHaveValue("Reduced while studying")
  })

  it("saves a rate and a sliding-scale note", async () => {
    const { refetch } = setup()
    mockUpdatePatient.mockImplementation(async ({ data }) => {
      mockPatient.mockReturnValue({ data: { id: "patient-1", ...data } })
      return {}
    })

    await userEvent.type(amount(), "90")
    await userEvent.type(screen.getByLabelText("Sliding-scale note"), " Reduced while studying ")
    await userEvent.click(save())

    expect(mockUpdatePatient).toHaveBeenCalledWith({
      patientId: "patient-1",
      data: { rate_cents: 9000, sliding_scale_note: "Reduced while studying" },
    })
    await waitFor(() => expect(mockUpdatePatient).toHaveBeenCalled())
    refetch()
    expect(await screen.findByRole("status")).toHaveTextContent("Saved")
    expect(screen.getByText(/own rate applies: \$90\.00 per session/)).toBeInTheDocument()
  })

  it("clearing the amount and the note sends null, returning the client to the default", async () => {
    setup({ rate_cents: 9000, sliding_scale_note: "Reduced while studying" })

    await userEvent.clear(amount())
    await userEvent.clear(screen.getByLabelText("Sliding-scale note"))
    await userEvent.click(save())

    expect(mockUpdatePatient).toHaveBeenCalledWith({
      patientId: "patient-1",
      data: { rate_cents: null, sliding_scale_note: null },
    })
  })

  it("refuses an amount it cannot read, without saving", async () => {
    setup()

    await userEvent.type(amount(), "ninety")
    await userEvent.click(save())

    expect(screen.getByRole("alert")).toHaveTextContent("Enter an amount")
    expect(mockUpdatePatient).not.toHaveBeenCalled()
  })

  it("says so when the save fails", async () => {
    mockUpdatePatient.mockRejectedValue(new Error("boom"))
    setup()

    await userEvent.type(amount(), "90")
    await userEvent.click(save())

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("The rate could not be saved."),
    )
  })

  it("shows a role that may only see the rate what applies, with nothing to change", () => {
    setup({
      rate_cents: 9000,
      sliding_scale_note: "Reduced while studying",
      abilities: ["view_rates"],
    })

    expect(screen.getByText(/own rate applies: \$90\.00 per session/)).toBeInTheDocument()
    expect(screen.getByText("Sliding scale: Reduced while studying")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Save rate" })).not.toBeInTheDocument()
  })
})
