// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * "When it's offered": the service's week as the server reads it from its
 * rules, saved whole on each change, with the server's warnings shown.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { ServiceWhen } from "../ServiceWhen"
import { renderWithProviders } from "@/test/renderWithProviders"
import type { ServiceWhenResponse, WhenDay, WhenRange } from "@/types/scheduling"

const mockGet = vi.fn()
const mockSave = vi.fn()

vi.mock("@/lib/api/appointmentTypes", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/appointmentTypes")>()),
  getServiceWhen: (...a: unknown[]) => mockGet(...a),
  saveServiceWhen: (...a: unknown[]) => mockSave(...a),
}))

const ANY: WhenDay[] = Array.from({ length: 7 }, (_, d) => ({ day_of_week: d, offered: "any", ranges: [] }))

function range(start: string, end: string, only = false): WhenRange {
  return { start, end, only_this_service: only, enforcement: "hard" }
}

function week(changes: Record<number, Omit<WhenDay, "day_of_week">>): WhenDay[] {
  return ANY.map((d) => (changes[d.day_of_week] ? { day_of_week: d.day_of_week, ...changes[d.day_of_week] } : d))
}

function answer(days: WhenDay[], more: Partial<ServiceWhenResponse> = {}): ServiceWhenResponse {
  return { days, one_clinician: false, warnings: [], ...more }
}

function renderWhen(first: ServiceWhenResponse) {
  mockGet.mockResolvedValue(first)
  renderWithProviders(<ServiceWhen appointmentTypeId="type-intake" serviceName="Intake" />)
}

const when = () => screen.findByRole("radiogroup", { name: "When it's offered" })
const day = (name: string) => screen.getByRole("radiogroup", { name })
const checked = (group: HTMLElement) => group.querySelector('[aria-checked="true"]')?.textContent

describe("When it's offered", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockSave.mockImplementation((_id: string, days: WhenDay[]) => {
      mockGet.mockResolvedValue(answer(days))
      return Promise.resolve(answer(days))
    })
  })

  it("is whenever the clinician is working when the service has no times of its own", async () => {
    renderWhen(answer(ANY))
    expect(checked(await when())).toBe("Whenever the clinician is working")
    expect(screen.queryByRole("radiogroup", { name: "Monday" })).toBeNull()
  })

  it("says you in a practice of one", async () => {
    renderWhen(answer(ANY, { one_clinician: true }))
    expect(checked(await when())).toBe("Whenever you're working")
  })

  it("shows each day as stored: set times, kept for the service, and not offered", async () => {
    renderWhen(
      answer(
        week({
          1: { offered: "times", ranges: [range("09:00", "12:00", true), range("13:15", "15:00")] },
          4: { offered: "none", ranges: [] },
        }),
      ),
    )
    expect(checked(await when())).toBe("Only at certain times")
    expect(checked(day("Monday"))).toBe("Any time")
    expect(checked(day("Tuesday"))).toBe("Set times")
    expect(checked(day("Friday"))).toBe("Not offered")
    expect(screen.getByRole("combobox", { name: "Tuesday from" })).toHaveTextContent("9:00 AM")
    expect(screen.getByRole("combobox", { name: "Tuesday to" })).toHaveTextContent("12:00 PM")
    expect(screen.getByRole("combobox", { name: "Tuesday from (2)" })).toHaveTextContent("1:15 PM")
    const tuesday = screen.getByTestId("service-when-Tuesday")
    const keeps = within(tuesday).getAllByRole("checkbox", { name: "Keep this time for Intake only" })
    expect(keeps.map((box) => (box as HTMLInputElement).checked)).toEqual([true, false])
  })

  it("sends nothing on choosing certain times, and the whole week once a day changes", async () => {
    const user = userEvent.setup()
    renderWhen(answer(ANY))
    await user.click(within(await when()).getByRole("radio", { name: "Only at certain times" }))
    expect(checked(day("Wednesday"))).toBe("Any time")
    expect(mockSave).not.toHaveBeenCalled()

    await user.click(within(day("Wednesday")).getByRole("radio", { name: "Set times" }))
    await waitFor(() => expect(mockSave).toHaveBeenCalledTimes(1))
    expect(mockSave.mock.calls[0]).toEqual([
      "type-intake",
      week({ 2: { offered: "times", ranges: [range("09:00", "17:00")] } }),
    ])
  })

  it("keeps a time for this service only, and shows it kept after the save", async () => {
    const user = userEvent.setup()
    renderWhen(answer(week({ 0: { offered: "times", ranges: [range("09:00", "12:00")] } })))
    const keep = await screen.findByRole("checkbox", { name: "Keep this time for Intake only" })
    await user.click(keep)
    await waitFor(() => expect(mockSave).toHaveBeenCalledTimes(1))
    expect(mockSave.mock.calls[0][1][0].ranges).toEqual([range("09:00", "12:00", true)])
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Keep this time for Intake only" })).toBeChecked())
  })

  it("shows the warnings the save returned", async () => {
    const user = userEvent.setup()
    const warning = "This leaves no Monday time for any other service."
    mockSave.mockImplementation((_id: string, days: WhenDay[]) => Promise.resolve(answer(days, { warnings: [warning] })))
    renderWhen(answer(week({ 0: { offered: "times", ranges: [range("09:00", "17:00")] } })))
    await user.click(await screen.findByRole("checkbox", { name: "Keep this time for Intake only" }))
    expect(await screen.findByRole("status")).toHaveTextContent(warning)
  })

  it("goes back to the saved week when a save fails", async () => {
    const user = userEvent.setup()
    mockSave.mockRejectedValue(new Error("down"))
    renderWhen(answer(week({ 0: { offered: "times", ranges: [range("09:00", "12:00")] } })))
    await user.click(within(await screen.findByRole("radiogroup", { name: "Monday" })).getByRole("radio", { name: "Not offered" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("That change could not be saved. Try again.")
    expect(checked(day("Monday"))).toBe("Set times")
  })

  it("asks for an end after the start and sends nothing until there is one", async () => {
    const user = userEvent.setup()
    renderWhen(answer(week({ 3: { offered: "times", ranges: [range("09:00", "10:00")] } })))
    await user.click(await screen.findByRole("combobox", { name: "Thursday to" }))
    await user.click(screen.getByRole("option", { name: "8:00 AM" }))
    expect(screen.getByRole("alert")).toHaveTextContent("On Thursday, each time has to end after it starts.")
    expect(mockSave).not.toHaveBeenCalled()
  })

  it("adds a second time after the first", async () => {
    const user = userEvent.setup()
    renderWhen(answer(week({ 0: { offered: "times", ranges: [range("09:00", "12:00")] } })))
    await user.click(await screen.findByRole("button", { name: "Add a time" }))
    await waitFor(() => expect(mockSave).toHaveBeenCalledTimes(1))
    expect(mockSave.mock.calls[0][1][0].ranges).toEqual([range("09:00", "12:00"), range("12:00", "13:00")])
  })
})
