// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * What the appointment types card shows, by where it is and whether clients
 * can book.
 *
 * The same records are edited in Settings > Scheduling and in the billing
 * setup wizard, and the two ask different questions of them:
 *
 *   * while the practice does not let clients book, the per-type Self-book
 *     switch and the patients' cancel/reschedule cutoffs are hidden — shown,
 *     they could only ever sit there disabled;
 *   * when Pablo may offer a type stays in Scheduling either way, because it
 *     is about Pablo's offers, not the client's booking;
 *   * the billing wizard shows what billing needs and nothing about offering
 *     or booking, whatever the policy says.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { AppointmentTypesCard } from "../AppointmentTypesCard"
import { renderWithProviders } from "@/test/renderWithProviders"
import { peopleWords, type PeopleTerm } from "@/lib/peopleTerm"

const peopleTerm = vi.hoisted(() => ({ current: "clients" as PeopleTerm }))

vi.mock("@/hooks/usePeopleTerm", async (orig) => ({
  ...(await orig<typeof import("@/hooks/usePeopleTerm")>()),
  usePeopleTerm: () => peopleWords(peopleTerm.current),
}))

const mockTypes = vi.fn()
const mockPolicy = vi.fn()
const mockUpdateType = vi.fn()
const mockUpdatePolicy = vi.fn()

vi.mock("@/lib/api/appointmentTypes", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/appointmentTypes")>()),
  listAppointmentTypes: (...a: unknown[]) => mockTypes(...a),
  updateAppointmentType: (...a: unknown[]) => mockUpdateType(...a),
}))

vi.mock("@/lib/api/schedulingPolicy", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/schedulingPolicy")>()),
  getSchedulingPolicy: (...a: unknown[]) => mockPolicy(...a),
  updateSchedulingPolicy: (...a: unknown[]) => mockUpdatePolicy(...a),
}))

// How long a save waits for the one before it; one test shortens it.
const saveWait = vi.hoisted(() => ({ ms: undefined as number | undefined }))

vi.mock("../saveQueue", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../saveQueue")>()
  return { ...actual, createSaveQueue: () => actual.createSaveQueue(saveWait.ms) }
})

let isPracticeAdmin = true

vi.mock("@/components/settings/useSettingsPreferences", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/settings/useSettingsPreferences")>()),
  useSettingsUserStatus: () => ({ data: { is_practice_admin: isPracticeAdmin } }),
}))

const SESSION = {
  id: "type_session",
  user_id: "user_1",
  name: "Session",
  default_fee_cents: 16000,
  duration_minutes: 50,
  cpt: null,
  audience: "existing",
  min_notice_hours: null,
  earliest_offer_business_days: 0,
  horizon: 10,
  horizon_unit: "days",
  self_bookable: true,
  offerable: true,
  created_at: null,
  updated_at: null,
}

function policy(selfBook: boolean) {
  return {
    min_notice_hours: 24,
    max_horizon_days: 60,
    cancel_cutoff_hours: 24,
    reschedule_cutoff_hours: 24,
    pending_hold_hours: 72,
    self_book_existing: selfBook,
    self_book_new: false,
    self_book_mode: "request",
    new_patient_flow: "consult",
    intake_forms_due_hours: 48,
  }
}

describe("AppointmentTypesCard — booking controls", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUpdateType.mockReset()
    mockUpdatePolicy.mockReset()
    saveWait.ms = undefined
    isPracticeAdmin = true
    mockTypes.mockResolvedValue({ data: [SESSION], migrated: false })
  })

  it("hides the Self-book switch while clients cannot book, and keeps when Pablo may offer", async () => {
    mockPolicy.mockResolvedValue(policy(false))
    renderWithProviders(<AppointmentTypesCard />)

    expect(await screen.findByTestId("appointment-type-offering")).toHaveTextContent(
      "Bookable from 1 day (default) to 10 days ahead",
    )
    await waitFor(() => expect(mockPolicy).toHaveBeenCalled())
    expect(screen.queryByRole("switch", { name: "Session self-book" })).not.toBeInTheDocument()
  })

  it("shows the Self-book switch once clients can book, and it saves", async () => {
    mockPolicy.mockResolvedValue(policy(true))
    mockUpdateType.mockResolvedValue({ ...SESSION, self_bookable: false })
    renderWithProviders(<AppointmentTypesCard />)

    const toggle = await screen.findByRole("switch", { name: "Session self-book" })
    expect(toggle).toHaveAttribute("aria-checked", "true")
    await userEvent.click(toggle)
    expect(mockUpdateType).toHaveBeenCalledWith("type_session", { self_bookable: false }, undefined)
  })

  it("sends a second save to a service only after the first has answered", async () => {
    // Picking a unit saves, and so does the number typed straight after. Sent
    // together, the first can answer last and put its value back.
    mockPolicy.mockResolvedValue(policy(false))
    let answerFirst: (saved: unknown) => void = () => {}
    mockUpdateType
      .mockImplementationOnce(() => new Promise((resolve) => (answerFirst = resolve)))
      .mockResolvedValue({ ...SESSION, min_notice_hours: 4 })
    const user = userEvent.setup({ delay: null })
    renderWithProviders(<AppointmentTypesCard />)

    await user.click(await screen.findByRole("button", { name: "Expand" }))
    await user.click(await screen.findByRole("combobox", { name: "As soon as: unit" }))
    await user.click(screen.getByRole("option", { name: "hours" }))
    const soon = await screen.findByRole("spinbutton", { name: "As soon as: number" })
    await user.clear(soon)
    await user.type(soon, "4{Enter}")

    // Long enough for a save that was not held back to have gone out.
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(mockUpdateType.mock.calls.map((call) => call[1])).toEqual([{ min_notice_hours: 1 }])

    answerFirst({ ...SESSION, min_notice_hours: 1 })
    await waitFor(() =>
      expect(mockUpdateType.mock.calls.map((call) => call[1])).toEqual([
        { min_notice_hours: 1 },
        { min_notice_hours: 4 },
      ]),
    )
  })

  it("keeps showing the number just typed while its save waits, whatever the list says meanwhile", async () => {
    mockPolicy.mockResolvedValue(policy(false))
    let answerFirst: (saved: unknown) => void = () => {}
    let answerSecond: (saved: unknown) => void = () => {}
    mockUpdateType
      .mockImplementationOnce(() => new Promise((resolve) => (answerFirst = resolve)))
      .mockImplementationOnce(() => new Promise((resolve) => (answerSecond = resolve)))
    const user = userEvent.setup({ delay: null })
    renderWithProviders(<AppointmentTypesCard />)

    await user.click(await screen.findByRole("button", { name: "Expand" }))
    await user.click(await screen.findByRole("combobox", { name: "As soon as: unit" }))
    await user.click(screen.getByRole("option", { name: "hours" }))
    const soon = () => screen.getByRole("spinbutton", { name: "As soon as: number" })
    await user.clear(soon())
    await user.type(soon(), "4{Enter}")

    // The first save answers, and the list fetched after it carries its value, 1 hour.
    mockTypes.mockResolvedValue({ data: [{ ...SESSION, min_notice_hours: 1 }], migrated: false })
    answerFirst({ ...SESSION, min_notice_hours: 1 })
    await waitFor(() => expect(mockUpdateType).toHaveBeenCalledTimes(2))
    await waitFor(() =>
      expect(screen.getByTestId("appointment-type-offering")).toHaveTextContent("Bookable from 1 hour"),
    )
    expect(soon()).toHaveValue(4)

    mockTypes.mockResolvedValue({ data: [{ ...SESSION, min_notice_hours: 4 }], migrated: false })
    answerSecond({ ...SESSION, min_notice_hours: 4 })
    await waitFor(() =>
      expect(screen.getByTestId("appointment-type-offering")).toHaveTextContent("Bookable from 4 hours"),
    )
    expect(soon()).toHaveValue(4)
  })

  it("says the change was not saved when the save before it is never answered, and does not send it", async () => {
    saveWait.ms = 40
    mockPolicy.mockResolvedValue(policy(false))
    mockUpdateType.mockImplementation(() => new Promise(() => {}))
    const user = userEvent.setup({ delay: null })
    renderWithProviders(<AppointmentTypesCard />)

    await user.click(await screen.findByRole("button", { name: "Expand" }))
    await user.click(await screen.findByRole("combobox", { name: "As soon as: unit" }))
    await user.click(screen.getByRole("option", { name: "hours" }))
    const soon = () => screen.getByRole("spinbutton", { name: "As soon as: number" })
    await user.clear(soon())
    await user.type(soon(), "4{Enter}")

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't save that change. Please try again.")
    expect(mockUpdateType.mock.calls.map((call) => call[1])).toEqual([{ min_notice_hours: 1 }])
    // The unsent 4 is gone from the field, which shows what the server last gave: the default.
    expect(screen.getByRole("combobox", { name: "As soon as: unit" })).toHaveTextContent("Practice default (1 day)")
    expect(screen.queryByRole("spinbutton", { name: "As soon as: number" })).not.toBeInTheDocument()
  })

  it("sends a second save to the practice's default notice only after the first has answered", async () => {
    mockPolicy.mockResolvedValue(policy(false))
    let answerFirst: (saved: unknown) => void = () => {}
    mockUpdatePolicy
      .mockImplementationOnce(() => new Promise((resolve) => (answerFirst = resolve)))
      .mockResolvedValue({ ...policy(false), min_notice_hours: 4 })
    const user = userEvent.setup({ delay: null })
    renderWithProviders(<AppointmentTypesCard />)

    await user.click(await screen.findByRole("button", { name: /Defaults for all services/ }))
    await user.click(await screen.findByRole("combobox", { name: "Default notice: unit" }))
    await user.click(screen.getByRole("option", { name: "hour" }))
    const notice = await screen.findByRole("spinbutton", { name: "Default notice: number" })
    await user.clear(notice)
    await user.type(notice, "4{Enter}")

    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(mockUpdatePolicy.mock.calls.map((call) => call[0])).toEqual([{ min_notice_hours: 1 }])

    answerFirst({ ...policy(false), min_notice_hours: 1 })
    await waitFor(() =>
      expect(mockUpdatePolicy.mock.calls.map((call) => call[0])).toEqual([
        { min_notice_hours: 1 },
        { min_notice_hours: 4 },
      ]),
    )
  })

  it("sends a cutoff change after a default-notice save still out, and shows a failed one", async () => {
    mockPolicy.mockResolvedValue(policy(true))
    let answerFirst: (saved: unknown) => void = () => {}
    mockUpdatePolicy
      .mockImplementationOnce(() => new Promise((resolve) => (answerFirst = resolve)))
      .mockRejectedValue(new Error("save failed"))
    const user = userEvent.setup({ delay: null })
    renderWithProviders(<AppointmentTypesCard />)

    await user.click(await screen.findByRole("button", { name: /Defaults for all services/ }))
    await user.click(await screen.findByRole("combobox", { name: "Default notice: unit" }))
    await user.click(screen.getByRole("option", { name: "hour" }))
    await user.click(screen.getByRole("combobox", { name: "Cancel cutoff" }))
    await user.click(screen.getByRole("option", { name: "2 days before" }))

    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(mockUpdatePolicy.mock.calls.map((call) => call[0])).toEqual([{ min_notice_hours: 1 }])

    answerFirst({ ...policy(true), min_notice_hours: 1 })
    await waitFor(() =>
      expect(mockUpdatePolicy.mock.calls.map((call) => call[0])).toEqual([
        { min_notice_hours: 1 },
        { cancel_cutoff_hours: 48 },
      ]),
    )
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't save that change. Please try again.")
  })

  it("still sends the next save to a service after one has failed", async () => {
    mockPolicy.mockResolvedValue(policy(true))
    mockUpdateType
      .mockRejectedValueOnce(new Error("save failed"))
      .mockResolvedValue({ ...SESSION, self_bookable: false })
    const user = userEvent.setup({ delay: null })
    renderWithProviders(<AppointmentTypesCard />)

    const toggle = await screen.findByRole("switch", { name: "Session self-book" })
    await user.click(toggle)
    await waitFor(() => expect(mockUpdateType).toHaveBeenCalledTimes(1))
    await user.click(toggle)
    await waitFor(() => expect(mockUpdateType).toHaveBeenCalledTimes(2))
  })

  it("keeps the patients' cutoffs out of the defaults until they can book", async () => {
    mockPolicy.mockResolvedValue(policy(false))
    renderWithProviders(<AppointmentTypesCard />)

    await userEvent.click(await screen.findByRole("button", { name: /Defaults for all services/ }))

    expect(await screen.findByText("How much warning before any new booking")).toBeInTheDocument()
    expect(screen.queryByText("Clients may cancel until")).not.toBeInTheDocument()
    expect(screen.queryByText("Clients may reschedule until")).not.toBeInTheDocument()
  })

  it("keeps the default notice when the typed one is past a year", async () => {
    mockPolicy.mockResolvedValue(policy(false))
    renderWithProviders(<AppointmentTypesCard />)

    await userEvent.click(await screen.findByRole("button", { name: /Defaults for all services/ }))
    const notice = await screen.findByRole("spinbutton", { name: "Default notice: number" })
    await userEvent.clear(notice)
    await userEvent.type(notice, "366")
    await userEvent.tab()

    expect(mockUpdatePolicy).not.toHaveBeenCalled()
    expect(notice).toHaveValue(1)
    expect(notice).toHaveAttribute("max", "365")
  })

  it("shows the cutoffs once clients can book", async () => {
    mockPolicy.mockResolvedValue(policy(true))
    renderWithProviders(<AppointmentTypesCard />)

    await userEvent.click(await screen.findByRole("button", { name: /Defaults for all services/ }))

    expect(await screen.findByText("Clients may cancel until")).toBeInTheDocument()
    expect(screen.getByText("Clients may reschedule until")).toBeInTheDocument()
  })

  it("shows the defaults read-only, with the reason, to a clinician who is not an admin", async () => {
    isPracticeAdmin = false
    mockPolicy.mockResolvedValue(policy(true))
    renderWithProviders(<AppointmentTypesCard />)

    await userEvent.click(await screen.findByRole("button", { name: /Defaults for all services/ }))

    expect(await screen.findByTestId("practice-admin-only")).toBeInTheDocument()
    expect(screen.getByRole("combobox", { name: "Default notice: unit" })).toBeDisabled()
    expect(screen.getByRole("spinbutton", { name: "Default notice: number" })).toBeDisabled()
    expect(screen.getByRole("combobox", { name: "Cancel cutoff" })).toBeDisabled()
    expect(screen.getByRole("combobox", { name: "Reschedule cutoff" })).toBeDisabled()
  })

  it("names the cutoffs with the clinician's own word", async () => {
    peopleTerm.current = "patients"
    try {
      mockPolicy.mockResolvedValue(policy(true))
      renderWithProviders(<AppointmentTypesCard />)

      await userEvent.click(await screen.findByRole("button", { name: /Defaults for all services/ }))

      expect(await screen.findByText("Patients may cancel until")).toBeInTheDocument()
      expect(screen.getByText("Patients may reschedule until")).toBeInTheDocument()
    } finally {
      peopleTerm.current = "clients"
    }
  })

  it("in the billing wizard, shows what billing needs and nothing about offering or booking", async () => {
    mockPolicy.mockResolvedValue(policy(true))
    renderWithProviders(<AppointmentTypesCard purpose="billing" />)

    expect(await screen.findByText("Session")).toBeInTheDocument()
    await waitFor(() => expect(mockPolicy).toHaveBeenCalled())
    expect(screen.queryByTestId("appointment-type-offering")).not.toBeInTheDocument()
    expect(screen.queryByRole("switch", { name: "Session self-book" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Defaults for all services/ })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Expand" }))
    expect(screen.getByLabelText(/service code/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/^fee/i)).toBeInTheDocument()
    expect(screen.queryByTestId("appointment-type-offering-fields")).not.toBeInTheDocument()
  })
})
