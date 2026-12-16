// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Adding and updating an application she filed herself.
 *
 * Bug classes covered:
 *   * a new application sent without its payer, or with a payer typed in
 *     rather than one of the practice's own.
 *   * a date input sent as a bare "YYYY-MM-DD", which the API refuses, or
 *     shifted a day by a UTC round trip.
 *   * an edit that can change the payer, which is fixed once filed.
 *   * a delete on one click.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { PanelApplicationForm } from "../PanelApplicationForm"
import type { PanelApplication } from "@/types/credentialing"

const create = vi.hoisted(() => vi.fn())
const update = vi.hoisted(() => vi.fn())
const remove = vi.hoisted(() => vi.fn())

vi.mock("@/hooks/useCredentialingChecklist", () => ({
  useCreatePanelApplication: () => ({ mutateAsync: create, isPending: false, isError: false }),
  useUpdatePanelApplication: () => ({ mutateAsync: update, isPending: false, isError: false }),
  useDeletePanelApplication: () => ({ mutateAsync: remove, isPending: false, isError: false }),
}))

vi.mock("@/hooks/useCoverage", () => ({
  usePayers: () => ({
    data: {
      data: [
        { id: "payer-optum", name: "Optum" },
        { id: "payer-cigna", name: "Cigna" },
      ],
    },
  }),
}))

/** Midnight on that day on the browser's calendar, as the API receives it. */
const startOf = (year: number, month: number, day: number) =>
  new Date(year, month - 1, day).toISOString()

const mine: PanelApplication = {
  id: "row-1",
  payer_name: "Optum",
  status: "submitted",
  action_owner: "therapist",
  filed_by: "clinician",
  needs_you: false,
  awaiting: null,
  due_at: startOf(2027, 1, 10),
  reference: "OPT-1",
  submitted_at: startOf(2026, 12, 6),
  effective_at: null,
  notes: "Spoke to Dana.",
  days_since_submitted: 9,
}

beforeEach(() => {
  create.mockReset().mockResolvedValue({})
  update.mockReset().mockResolvedValue({})
  remove.mockReset().mockResolvedValue(undefined)
})

describe("adding one", () => {
  it("sends the payer she picked, the status and her dates as instants", async () => {
    const onOpenChange = vi.fn()
    render(<PanelApplicationForm open onOpenChange={onOpenChange} />)

    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled()
    fireEvent.change(screen.getByLabelText("Insurance company"), {
      target: { value: "payer-optum" },
    })
    fireEvent.change(screen.getByLabelText("Date you filed"), {
      target: { value: "2026-12-06" },
    })
    fireEvent.change(screen.getByLabelText("Follow up on"), {
      target: { value: "2027-01-10" },
    })
    fireEvent.change(screen.getByLabelText(/their reference number/i), {
      target: { value: " OPT-1 " },
    })
    fireEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create).toHaveBeenCalledWith({
      payer_id: "payer-optum",
      status: "submitted",
      submitted_at: startOf(2026, 12, 6),
      due_at: startOf(2027, 1, 10),
      effective_at: null,
      reference: "OPT-1",
      notes: null,
    })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("points to the payers page when hers is missing", () => {
    render(<PanelApplicationForm open onOpenChange={vi.fn()} />)

    expect(screen.getByRole("link", { name: /not listed\? add it in your payers/i })).toHaveAttribute(
      "href",
      "/dashboard/billing/setup/payers",
    )
  })

  it("offers every status in her words", () => {
    render(<PanelApplicationForm open onOpenChange={vi.fn()} />)

    const status = screen.getByLabelText("Where it stands")
    expect(status).toHaveValue("submitted")
    expect(screen.getByRole("option", { name: "In network" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "effective" })).not.toBeInTheDocument()
  })

  it("keeps the form open when the save fails", async () => {
    create.mockRejectedValue(new Error("boom"))
    const onOpenChange = vi.fn()
    render(<PanelApplicationForm open onOpenChange={onOpenChange} />)

    fireEvent.change(screen.getByLabelText("Insurance company"), {
      target: { value: "payer-cigna" },
    })
    fireEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(onOpenChange).not.toHaveBeenCalled()
  })
})

describe("updating one she filed", () => {
  it("starts from the row, on her calendar, and cannot change the payer", () => {
    render(<PanelApplicationForm open onOpenChange={vi.fn()} application={mine} />)

    expect(screen.getByRole("heading", { name: "Update Optum" })).toBeInTheDocument()
    expect(screen.queryByLabelText("Insurance company")).not.toBeInTheDocument()
    expect(screen.getByLabelText("Date you filed")).toHaveValue("2026-12-06")
    expect(screen.getByLabelText("Follow up on")).toHaveValue("2027-01-10")
    expect(screen.getByLabelText(/their reference number/i)).toHaveValue("OPT-1")
  })

  it("records it as in network, with the date, and clears what she emptied", async () => {
    render(<PanelApplicationForm open onOpenChange={vi.fn()} application={mine} />)

    fireEvent.change(screen.getByLabelText("Where it stands"), {
      target: { value: "effective" },
    })
    fireEvent.change(screen.getByLabelText("In network since"), {
      target: { value: "2027-02-01" },
    })
    fireEvent.change(screen.getByLabelText("Follow up on"), { target: { value: "" } })
    fireEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(update).toHaveBeenCalledTimes(1))
    expect(update).toHaveBeenCalledWith({
      id: "row-1",
      changes: {
        status: "effective",
        submitted_at: startOf(2026, 12, 6),
        due_at: null,
        effective_at: startOf(2027, 2, 1),
        reference: "OPT-1",
        notes: "Spoke to Dana.",
      },
    })
    expect(create).not.toHaveBeenCalled()
  })

  it("asks once more before removing it", async () => {
    const onOpenChange = vi.fn()
    render(<PanelApplicationForm open onOpenChange={onOpenChange} application={mine} />)

    fireEvent.click(screen.getByRole("button", { name: "Remove" }))
    expect(remove).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole("button", { name: "Yes, remove it" }))

    await waitFor(() => expect(remove).toHaveBeenCalledWith("row-1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })
})
