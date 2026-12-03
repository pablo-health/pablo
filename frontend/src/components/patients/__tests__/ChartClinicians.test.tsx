// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** The chart's Clinicians section: who treats the client, and the owner's or primary's changes. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { ChartClinicians } from "../ChartClinicians"
import type { PatientCliniciansResponse } from "@/lib/api/patientClinicians"
import { peopleWords } from "@/lib/peopleTerm"

const mockData = vi.fn()
const mockMutate = vi.fn()

vi.mock("@/hooks/usePatientClinicians", () => ({
  usePatientClinicians: () => ({ data: mockData() }),
  useChangePatientClinicians: () => ({ mutate: mockMutate, isPending: false, isError: false }),
}))
vi.mock("@/hooks/usePeopleTerm", async (orig) => ({
  ...(await orig<typeof import("@/hooks/usePeopleTerm")>()),
  usePeopleTerm: () => peopleWords("clients"),
}))

const AVERY = { user_id: "a", name: "Avery Ashworth" }
const BLAIR = { user_id: "b", name: "Blair Bose" }
const CASEY = { user_id: "c", name: "Casey Cho" }

function given(data: Partial<PatientCliniciansResponse>) {
  mockData.mockReturnValue({
    clinicians: [{ ...AVERY, role: "primary" }],
    can_manage: true,
    options: [AVERY, BLAIR, CASEY],
    ...data,
  })
}

describe("ChartClinicians", () => {
  beforeEach(() => vi.clearAllMocks())

  it("lists who treats the client, with a way to remove anyone but the primary", () => {
    given({ clinicians: [{ ...AVERY, role: "primary" }, { ...CASEY, role: "co_treating" }] })
    render(<ChartClinicians patientId="p1" />)

    expect(screen.getByText("Avery Ashworth")).toBeInTheDocument()
    expect(screen.getByText("Co-treating")).toBeInTheDocument()
    const removes = screen.getAllByRole("button", { name: "Remove" })
    expect(removes).toHaveLength(1)
  })

  it("adds a co-treating clinician chosen from those not already treating the client", async () => {
    given({})
    render(<ChartClinicians patientId="p1" />)

    await userEvent.click(screen.getByRole("button", { name: "Add a clinician" }))
    const choice = screen.getByLabelText("Co-treating clinician")
    expect(screen.queryByRole("option", { name: "Avery Ashworth" })).toBeNull()
    await userEvent.selectOptions(choice, "c")
    await userEvent.click(screen.getByRole("button", { name: "Add" }))

    expect(mockMutate).toHaveBeenCalledWith({ kind: "add", userId: "c" }, expect.anything())
  })

  it("transfers, keeping the old primary on unless that is unticked", async () => {
    given({})
    render(<ChartClinicians patientId="p1" />)

    await userEvent.click(screen.getByRole("button", { name: "Transfer" }))
    await userEvent.selectOptions(screen.getByLabelText("New primary clinician"), "b")
    await userEvent.click(screen.getByLabelText("Keep Avery Ashworth on as co-treating"))
    await userEvent.click(screen.getByRole("button", { name: "Transfer this client" }))

    expect(mockMutate).toHaveBeenCalledWith(
      { kind: "transfer", userId: "b", keepPrevious: false },
      expect.anything(),
    )
  })

  it("shows a co-treating clinician the list and no changes", () => {
    given({
      clinicians: [{ ...AVERY, role: "primary" }, { ...CASEY, role: "co_treating" }],
      can_manage: false,
      options: [],
    })
    render(<ChartClinicians patientId="p1" />)

    expect(screen.getByText("Casey Cho")).toBeInTheDocument()
    expect(screen.queryByRole("button")).toBeNull()
  })

  it("stays out of the way when the clinician treats the client alone with nobody to add", () => {
    given({ options: [AVERY] })
    const { container } = render(<ChartClinicians patientId="p1" />)
    expect(container).toBeEmptyDOMElement()
  })
})
