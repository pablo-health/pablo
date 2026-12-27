// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { RemovedAppointmentsSection } from "../RemovedAppointmentsSection"
import type { RemovedAppointment, RemovedAppointmentsResponse } from "@/lib/api/practiceMembers"
import { ApiError } from "@/lib/api/client"

const mutate = vi.fn()
const state = {
  data: undefined as RemovedAppointmentsResponse | undefined,
  error: null as unknown,
}

vi.mock("@/hooks/usePracticeMembers", () => ({
  useRemovedAppointments: () => ({ data: state.data }),
  useRearrangeRemovedAppointment: () => ({
    mutate,
    reset: vi.fn(),
    isPending: false,
    isError: state.error !== null,
    error: state.error,
  }),
}))

function appointment(overrides: Partial<RemovedAppointment> = {}): RemovedAppointment {
  return {
    id: "a1",
    start_at: "2026-12-30T15:00:00Z",
    end_at: "2026-12-30T15:50:00Z",
    status: "confirmed",
    clinician_id: "b",
    clinician_name: "Blair Bose",
    appointment_type: "Intake",
    recurring: false,
    client_name: "Xan Client",
    primary_clinician_id: "d",
    clinician_options: ["c", "d"],
    ...overrides,
  }
}

function show(...appointments: RemovedAppointment[]) {
  state.data = {
    appointments,
    clinicians: [
      { user_id: "c", name: "Casey Cho" },
      { user_id: "d", name: "Devon Diaz" },
    ],
  }
  return render(<RemovedAppointmentsSection />)
}

describe("RemovedAppointmentsSection", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    state.data = undefined
    state.error = null
  })

  it("shows nothing when nothing needs rearranging", () => {
    const { container } = show()
    expect(container).toBeEmptyDOMElement()
  })

  it("names the client, the clinician who left and the type", () => {
    show(appointment())
    expect(screen.getByText("Xan Client")).toBeInTheDocument()
    expect(screen.getByText(/with Blair Bose · Intake/)).toBeInTheDocument()
  })

  it("reassigns to the client's current primary unless another is picked", async () => {
    show(appointment())
    const user = userEvent.setup()
    await user.click(screen.getByRole("button", { name: "Reassign" }))
    expect(screen.getByRole("combobox")).toHaveValue("d")
    await user.selectOptions(screen.getByRole("combobox"), "c")
    await user.click(screen.getByRole("button", { name: "Reassign" }))
    expect(mutate).toHaveBeenCalledWith(
      { kind: "reassign", id: "a1", clinicianId: "c" },
      expect.anything(),
    )
  })

  it("reschedules to a new time with the picked clinician", async () => {
    show(appointment())
    const user = userEvent.setup()
    await user.click(screen.getByRole("button", { name: "Reschedule" }))
    expect(screen.getByRole("combobox")).toHaveValue("d")
    await user.selectOptions(screen.getByRole("combobox"), "c")
    const time = screen.getByLabelText("New time for Xan Client")
    await user.clear(time)
    await user.type(time, "2027-01-04T09:30")
    await user.click(screen.getByRole("button", { name: "Save time" }))
    expect(mutate).toHaveBeenCalledWith(
      {
        kind: "reassign",
        id: "a1",
        clinicianId: "c",
        startAt: new Date("2027-01-04T09:30").toISOString(),
      },
      expect.anything(),
    )
  })

  it("offers only cancel when nobody sees the client", async () => {
    show(appointment({ client_name: null, primary_clinician_id: null, clinician_options: [] }))
    expect(screen.queryByRole("button", { name: "Reassign" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Reschedule" })).not.toBeInTheDocument()
    const user = userEvent.setup()
    await user.click(screen.getByRole("button", { name: "Cancel" }))
    await user.click(screen.getByRole("button", { name: "Cancel appointment" }))
    expect(mutate).toHaveBeenCalledWith({ kind: "cancel", id: "a1" }, expect.anything())
  })

  it("says when someone else already changed it", () => {
    state.error = new ApiError("NOT_FOUND", "gone", {}, 404)
    show(appointment())
    expect(screen.getByRole("alert")).toHaveTextContent("Someone already changed this appointment.")
  })
})
