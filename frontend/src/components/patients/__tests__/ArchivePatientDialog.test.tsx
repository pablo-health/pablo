// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { ArchivePatientDialog } from "../ArchivePatientDialog"
import * as patientsApi from "@/lib/api/patients"
import { ToastProvider } from "@/components/ui/Toast"
import { createMockPatient } from "@/test/factories"

const mockPush = vi.fn()
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mockPush }) }))
vi.mock("@/lib/api/patients")

const patient = createMockPatient({ id: "p1", first_name: "Jane", last_name: "Doe" })

function renderDialog(onOpenChange = vi.fn(), subject = patient) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <ArchivePatientDialog patient={subject} open={true} onOpenChange={onOpenChange} />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return onOpenChange
}

describe("ArchivePatientDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("says the chart is kept and can be reactivated, in the clinician's word", () => {
    renderDialog()
    expect(screen.getByRole("heading", { name: "Archive Client" })).toBeInTheDocument()
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Archive Jane Doe? Their chart, sessions and notes are kept, and you can reactivate them from Archived at any time.",
    )
  })

  it("says what is missing on click with nothing filled in, and archives nothing", async () => {
    const user = userEvent.setup()
    renderDialog()

    const archive = screen.getByRole("button", { name: "Archive" })
    expect(archive).toBeEnabled()
    await user.click(archive)

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Check the box to confirm your retention obligations.Type Doe to confirm.",
    )
    expect(patientsApi.deletePatient).not.toHaveBeenCalled()
  })

  it("flags a wrong last name even with the box checked", async () => {
    const user = userEvent.setup()
    renderDialog()

    await user.click(screen.getByRole("checkbox", { name: /retention obligations/i }))
    await user.type(screen.getByLabelText(/to confirm/i), "Dough")
    await user.click(screen.getByRole("button", { name: "Archive" }))

    expect(screen.getByRole("alert")).toHaveTextContent(
      "The name you typed doesn't match. Type Doe to confirm.",
    )
    expect(patientsApi.deletePatient).not.toHaveBeenCalled()
  })

  it("asks for the box when only the name is right", async () => {
    const user = userEvent.setup()
    renderDialog()

    await user.type(screen.getByLabelText(/to confirm/i), "Doe")
    await user.click(screen.getByRole("button", { name: "Archive" }))

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Check the box to confirm your retention obligations.",
    )
    expect(screen.getByRole("alert")).not.toHaveTextContent("Type Doe")
    expect(patientsApi.deletePatient).not.toHaveBeenCalled()
  })

  it("archives with the attestation and goes back to the client list", async () => {
    const user = userEvent.setup()
    vi.mocked(patientsApi.deletePatient).mockResolvedValue({ message: "ok" })
    const onOpenChange = renderDialog()

    await user.click(screen.getByRole("checkbox", { name: /retention obligations/i }))
    await user.type(screen.getByLabelText(/to confirm/i), "  doe ")
    await user.click(screen.getByRole("button", { name: "Archive" }))

    await waitFor(() => {
      expect(patientsApi.deletePatient).toHaveBeenCalledWith("p1", true, undefined)
    })
    await waitFor(() => {
      expect(mockPush).toHaveBeenCalledWith("/dashboard/patients")
    })
    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(screen.getByText("Archived Jane Doe.")).toBeInTheDocument()
  })

  it("confirms with the first name when the chart has no last name yet", async () => {
    const user = userEvent.setup()
    vi.mocked(patientsApi.deletePatient).mockResolvedValue({ message: "ok" })
    renderDialog(vi.fn(), createMockPatient({ id: "p2", first_name: "Sam", last_name: "" }))

    expect(screen.getByLabelText(/to confirm/i)).toBeInTheDocument()
    await user.click(screen.getByRole("checkbox", { name: /retention obligations/i }))
    await user.type(screen.getByLabelText(/to confirm/i), "Sam")
    await user.click(screen.getByRole("button", { name: "Archive" }))

    await waitFor(() => {
      expect(patientsApi.deletePatient).toHaveBeenCalledWith("p2", true, undefined)
    })
  })

  it("keeps the dialog open with an error when archiving fails", async () => {
    const user = userEvent.setup()
    vi.mocked(patientsApi.deletePatient).mockRejectedValue(new Error("boom"))
    const onOpenChange = renderDialog()

    await user.click(screen.getByRole("checkbox", { name: /retention obligations/i }))
    await user.type(screen.getByLabelText(/to confirm/i), "Doe")
    await user.click(screen.getByRole("button", { name: "Archive" }))

    await waitFor(() => {
      expect(screen.getByText("Could not archive this client. Please try again.")).toBeInTheDocument()
    })
    expect(onOpenChange).not.toHaveBeenCalledWith(false)
    expect(mockPush).not.toHaveBeenCalled()
  })
})
