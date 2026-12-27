// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { AppointmentResponse } from "@/types/scheduling"
import { VisitCodesSection, codesToSave } from "../VisitCodesEditor"

const gates = {
  filesClaims: true as boolean | undefined,
  mayCode: true,
  me: { id: "me" } as { id: string } | undefined,
}
const mockUpdate = vi.fn()
const mockAbility = vi.fn()
const updateState = { isPending: false, error: null as Error | null }

vi.mock("../billingSlots.extensions", () => ({ useFilesClaims: () => gates.filesClaims }))
vi.mock("@/hooks/usePatients", () => ({
  usePatientAbility: (...args: unknown[]) => {
    mockAbility(...args)
    return gates.mayCode
  },
}))
vi.mock("@/hooks/useUserProfile", () => ({ useUserProfile: () => ({ data: gates.me }) }))
vi.mock("@/hooks/useAppointmentTypes", () => ({
  useAppointmentTypes: () => ({
    data: { data: [{ id: "type-60", cpt: "90837" }], total: 1, migrated: false },
  }),
}))
vi.mock("@/hooks/useVisitCodes", () => ({
  useVisitCodes: () => ({ data: undefined }),
  useSetVisitCodes: () => ({ mutate: vi.fn(), isPending: false, error: null }),
}))
vi.mock("@/hooks/useAppointments", () => ({
  useUpdateAppointment: () => ({ mutate: mockUpdate, ...updateState }),
}))

function visit(overrides: Partial<AppointmentResponse> = {}): AppointmentResponse {
  return {
    id: "appt-1",
    user_id: "me",
    patient_id: "client-1",
    appointment_type_id: "type-60",
    service_code: null,
    modifiers: null,
    unit_count: null,
    diagnosis_codes: ["F41.1"],
    ...overrides,
  } as AppointmentResponse
}

function savedPayload() {
  return mockUpdate.mock.calls[0][0]
}

describe("VisitCodesSection", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    gates.filesClaims = true
    gates.mayCode = true
    gates.me = { id: "me" }
    updateState.isPending = false
    updateState.error = null
  })

  it.each([false, undefined])("is not offered when the practice files no claims (%s)", (answer) => {
    gates.filesClaims = answer
    render(<VisitCodesSection appointment={visit()} />)
    expect(screen.queryByTestId("visit-codes")).not.toBeInTheDocument()
  })

  it("is not offered to a role that may not code the visit, nor before the role is known", () => {
    gates.mayCode = false
    render(<VisitCodesSection appointment={visit()} />)
    expect(screen.queryByTestId("visit-codes")).not.toBeInTheDocument()
    expect(mockAbility).toHaveBeenCalledWith("client-1", "code_visit", { untilLoaded: false })
  })

  it("is not offered on a colleague's visit, nor before the caller is known", () => {
    const { rerender } = render(<VisitCodesSection appointment={visit({ user_id: "a-colleague" })} />)
    expect(screen.queryByTestId("visit-codes")).not.toBeInTheDocument()
    gates.me = undefined
    rerender(<VisitCodesSection appointment={visit()} />)
    expect(screen.queryByTestId("visit-codes")).not.toBeInTheDocument()
    gates.me = { id: "me" }
    rerender(<VisitCodesSection appointment={visit()} />)
    expect(screen.getByTestId("visit-codes")).toBeInTheDocument()
  })

  it("starts an uncoded visit from its type's service code and saves it with the diagnoses", async () => {
    render(<VisitCodesSection appointment={visit()} />)
    expect(screen.getByLabelText("Service code")).toHaveValue("90837")
    await userEvent.click(screen.getByRole("button", { name: "Save codes" }))
    expect(savedPayload()).toEqual({
      appointmentId: "appt-1",
      data: { service_code: "90837", unit_count: 1, modifiers: [], diagnosis_codes: ["F41.1"] },
    })
  })

  it("keeps the code already on the visit over the type's", () => {
    render(<VisitCodesSection appointment={visit({ service_code: "90834" })} />)
    expect(screen.getByLabelText("Service code")).toHaveValue("90834")
  })

  it("saves what was typed, tidied, primary diagnosis first, and reports back", async () => {
    const onSaved = vi.fn()
    mockUpdate.mockImplementation((_vars, { onSuccess }) => onSuccess({ id: "appt-1" }))
    render(<VisitCodesSection appointment={visit({ appointment_type_id: null })} onSaved={onSaved} />)
    expect(screen.getByRole("button", { name: "Save codes" })).toBeDisabled()

    await userEvent.type(screen.getByLabelText("Service code"), " 90791 ")
    await userEvent.clear(screen.getByLabelText("Units"))
    await userEvent.type(screen.getByLabelText("Units"), "2")
    await userEvent.type(screen.getByLabelText("Modifiers"), "95")
    await userEvent.clear(screen.getByLabelText("Diagnoses"))
    await userEvent.type(screen.getByLabelText("Diagnoses"), "f32.9, f41.1")
    await userEvent.click(screen.getByRole("button", { name: "Save codes" }))

    expect(savedPayload().data).toEqual({
      service_code: "90791",
      unit_count: 2,
      modifiers: ["95"],
      diagnosis_codes: ["F32.9", "F41.1"],
    })
    expect(onSaved).toHaveBeenCalledWith({ id: "appt-1" })
    expect(screen.getByText("Saved.")).toBeInTheDocument()
  })

  it("shows the server's refusal", () => {
    updateState.error = new Error("Unknown ICD-10 code: Z99.NOPE")
    render(<VisitCodesSection appointment={visit()} />)
    expect(screen.getByRole("alert")).toHaveTextContent("Unknown ICD-10 code: Z99.NOPE")
  })
})

describe("codesToSave", () => {
  it("leaves out a blank code and a unit count that is not a whole number of at least one", () => {
    expect(
      codesToSave({ serviceCode: "  ", units: "0", modifiers: "", diagnoses: "" }),
    ).toEqual({ modifiers: [], diagnosis_codes: [] })
  })
})
