// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Setting up a group: only the name and the time have to be chosen, the other
 * five start filled in, and a client added past the size is shown, and sent,
 * as waiting.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, fireEvent, render, screen, within } from "@testing-library/react"
import { GroupForm, feeFromInput } from "../GroupForm"

const clients = [
  { id: "c1", first_name: "Ana", last_name: "Reyes" },
  { id: "c2", first_name: "Ben", last_name: "Okafor" },
]

const listEnabled = vi.fn()

vi.mock("@/hooks/usePatients", () => ({
  usePatientList: (_p: unknown, _t: unknown, options: { enabled: boolean }) => {
    listEnabled(options.enabled)
    return { data: options.enabled ? { data: clients } : undefined }
  },
}))

vi.mock("@/hooks/useAppointmentTypes", () => ({
  useAppointmentTypes: () => ({
    data: {
      data: [
        // Sorts before "Group", so only the 90853 code picks the group fee.
        { name: "Couples", cpt: "90847", default_fee_cents: 12000 },
        { name: "Individual", cpt: "90837", default_fee_cents: 15000 },
        { name: "Group", cpt: "90853", default_fee_cents: 6000 },
      ],
    },
  }),
}))

function search(text: string) {
  fireEvent.change(screen.getByLabelText("Add members"), { target: { value: text } })
  act(() => {
    vi.advanceTimersByTime(300)
  })
}

describe("GroupForm", () => {
  beforeEach(() => {
    vi.useFakeTimers()
    listEnabled.mockReset()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it("starts with five defaults and needs only a name and a time", () => {
    const onSubmit = vi.fn()
    render(<GroupForm saving={false} submitLabel="Set up group" onSubmit={onSubmit} />)

    expect(screen.getByRole("radio", { name: "Therapy" })).toHaveAttribute("aria-checked", "true")
    expect(screen.getByRole("radio", { name: "In person" })).toHaveAttribute("aria-checked", "true")
    expect(screen.getByLabelText("Minutes")).toHaveValue(90)
    expect(screen.getByLabelText("Size")).toHaveValue(8)
    expect(screen.getByLabelText("Fee per session")).toHaveValue("60.00")
    expect(screen.getByTestId("group-kind-notes")).toHaveTextContent(
      "A shared summary and a short note for each member.",
    )

    // Reading the client list records a view of every client on it.
    expect(listEnabled).toHaveBeenCalled()
    expect(listEnabled.mock.calls.every(([enabled]) => enabled === false)).toBe(true)

    const submit = screen.getByRole("button", { name: "Set up group" })
    expect(submit).toBeDisabled()
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Tuesday group" } })
    expect(submit).toBeDisabled()
    fireEvent.change(screen.getByLabelText("Every"), { target: { value: "1" } })
    fireEvent.change(screen.getByLabelText("At"), { target: { value: "18:00" } })
    expect(submit).toBeEnabled()

    fireEvent.click(submit)
    expect(onSubmit).toHaveBeenCalledWith(
      {
        name: "Tuesday group",
        kind: "therapy",
        weekday: 1,
        start_time: "18:00:00",
        duration_minutes: 90,
        place: "in_person",
        capacity: 8,
        fee_cents: 6000,
        room: null,
        video_link: null,
      },
      [],
    )
  })

  it("says what notes an education group makes", () => {
    render(<GroupForm saving={false} submitLabel="Set up group" onSubmit={vi.fn()} />)
    fireEvent.click(screen.getByRole("radio", { name: "Education" }))
    expect(screen.getByTestId("group-kind-notes")).toHaveTextContent(
      "A shared summary and an attendance line for each member.",
    )
  })

  it("adds a client past the size to the waitlist", () => {
    const onSubmit = vi.fn()
    render(<GroupForm saving={false} submitLabel="Set up group" onSubmit={onSubmit} />)
    fireEvent.change(screen.getByLabelText("Size"), { target: { value: "1" } })

    search("a")
    fireEvent.click(screen.getByRole("button", { name: "Add: Ana Reyes" }))
    search("b")
    const waitlist = screen.getByRole("button", { name: "Add to waitlist: Ben Okafor" })
    expect(waitlist).toHaveTextContent("Add to waitlist")
    fireEvent.click(waitlist)

    const picks = screen.getAllByTestId("group-pick")
    expect(within(picks[0]).getByText("Member")).toBeInTheDocument()
    expect(within(picks[1]).getByText("Waitlist 1")).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Skills" } })
    fireEvent.change(screen.getByLabelText("Every"), { target: { value: "0" } })
    fireEvent.change(screen.getByLabelText("At"), { target: { value: "09:30" } })
    fireEvent.click(screen.getByRole("button", { name: "Set up group" }))
    expect(onSubmit.mock.calls[0][1]).toEqual([
      { id: "c1", name: "Ana Reyes" },
      { id: "c2", name: "Ben Okafor" },
    ])
  })

  it("reads an empty fee as none and refuses one that is not an amount", () => {
    expect(feeFromInput("")).toBe(0)
    expect(feeFromInput("0.00")).toBe(0)
    expect(feeFromInput("$45.50")).toBe(4550)
    expect(feeFromInput("abc")).toBeNull()
  })
})
