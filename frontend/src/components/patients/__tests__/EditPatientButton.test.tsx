// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, fireEvent } from "@testing-library/react"
import type { PatientResponse } from "@/types/patients"

const { readOnlyMode } = vi.hoisted(() => ({ readOnlyMode: { readOnly: false } }))

vi.mock("@/lib/access/readOnlyMode", () => ({ useReadOnlyMode: () => readOnlyMode }))
// The form has its own suite; here it only has to report what it was asked to show.
vi.mock("../PatientForm", () => ({
  PatientForm: ({
    mode,
    patient,
    open,
    onArchive,
    onMerge,
  }: {
    mode: string
    patient?: PatientResponse
    open: boolean
    onArchive?: () => void
    onMerge?: () => void
  }) =>
    open ? (
      <div role="dialog">
        <span>{`${mode} ${patient?.id}`}</span>
        {onArchive && <button onClick={onArchive}>Archive client</button>}
        {onMerge && <button onClick={onMerge}>Merge with another record</button>}
      </div>
    ) : null,
}))
vi.mock("../merge/ClientMergeDialog", () => ({
  ClientMergeDialog: ({ patientId, open }: { patientId: string; open: boolean }) =>
    open ? <div role="region">{`merge ${patientId}`}</div> : null,
}))
vi.mock("../ArchivePatientDialog", () => ({
  ArchivePatientDialog: ({ patient, open }: { patient: PatientResponse; open: boolean }) =>
    open ? <div role="alertdialog">{`archive ${patient.id}`}</div> : null,
}))

import { EditPatientButton } from "../EditPatientButton"

const patient = { id: "patient-123", first_name: "Jane", last_name: "Doe" } as PatientResponse

describe("EditPatientButton", () => {
  beforeEach(() => {
    readOnlyMode.readOnly = false
  })

  it("opens the edit form for this patient", () => {
    render(<EditPatientButton patient={patient} />)
    expect(screen.queryByRole("dialog")).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "Edit" }))

    expect(screen.getByRole("dialog").firstChild?.textContent).toBe("edit patient-123")
  })

  it("leads from the edit form to the archive confirm for this patient", () => {
    render(<EditPatientButton patient={patient} />)
    fireEvent.click(screen.getByRole("button", { name: "Edit" }))
    expect(screen.queryByRole("alertdialog")).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "Archive client" }))

    expect(screen.queryByRole("dialog")).toBeNull()
    expect(screen.getByRole("alertdialog").textContent).toBe("archive patient-123")
  })

  it("offers the merge only when the viewer's abilities include it", () => {
    const { unmount } = render(<EditPatientButton patient={patient} />)
    fireEvent.click(screen.getByRole("button", { name: "Edit" }))
    expect(screen.queryByRole("button", { name: "Merge with another record" })).toBeNull()
    unmount()

    render(<EditPatientButton patient={{ ...patient, abilities: ["transfer", "merge"] }} />)
    fireEvent.click(screen.getByRole("button", { name: "Edit" }))
    fireEvent.click(screen.getByRole("button", { name: "Merge with another record" }))
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(screen.getByRole("region").textContent).toBe("merge patient-123")
  })

  it("is hidden in read-only mode", () => {
    readOnlyMode.readOnly = true
    render(<EditPatientButton patient={patient} />)
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull()
  })
})
