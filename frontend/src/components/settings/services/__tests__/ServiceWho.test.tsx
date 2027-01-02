// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The practice view of Services: an owner or admin in a practice of two or more
 * clinicians sees every clinician's services grouped, with "Who offers it".
 * Everyone else keeps their own services.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { AppointmentTypesCard } from "@/components/settings/AppointmentTypesCard"
import { ApiError } from "@/lib/api/client"
import { renderWithProviders } from "@/test/renderWithProviders"
import type { PracticeService, PracticeServicesResponse, WhenDay } from "@/types/scheduling"

const api = {
  listOwn: vi.fn(),
  listPractice: vi.fn(),
  update: vi.fn(),
  clinicians: vi.fn(),
  when: vi.fn(),
  create: vi.fn(),
  remove: vi.fn(),
  policy: vi.fn(),
}

vi.mock("@/lib/api/appointmentTypes", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/appointmentTypes")>()),
  listAppointmentTypes: () => api.listOwn(),
}))

vi.mock("@/lib/api/practiceServices", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/practiceServices")>()),
  listPracticeServices: () => api.listPractice(),
  updatePracticeService: (...a: unknown[]) => api.update(...a),
  setPracticeServiceClinicians: (...a: unknown[]) => api.clinicians(...a),
  setPracticeServiceWhen: (...a: unknown[]) => api.when(...a),
  createPracticeService: (...a: unknown[]) => api.create(...a),
  deletePracticeService: (...a: unknown[]) => api.remove(...a),
}))

vi.mock("@/lib/api/schedulingPolicy", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/schedulingPolicy")>()),
  getSchedulingPolicy: () => api.policy(),
}))

let isPracticeAdmin = true

vi.mock("@/components/settings/useSettingsPreferences", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/settings/useSettingsPreferences")>()),
  useSettingsUserStatus: () => ({ data: { is_practice_admin: isPracticeAdmin }, isPending: false }),
}))

const OWNER = { user_id: "u_owner", name: "Dana Reyes" }
const COLLEAGUE = { user_id: "u_col", name: "Sam Ortiz" }

const week = (offered: WhenDay["offered"] = "any"): WhenDay[] =>
  Array.from({ length: 7 }, (_, day) => ({ day_of_week: day, offered, ranges: [] }))

function service(over: Partial<PracticeService> = {}): PracticeService {
  return {
    name: "Intake",
    duration_minutes: 60,
    offered_by: [OWNER.user_id, COLLEAGUE.user_id],
    type_ids: { [OWNER.user_id]: "t_owner", [COLLEAGUE.user_id]: "t_col" },
    default_fee_cents: 18000,
    cpt: "90791",
    audience: "new",
    min_notice_hours: null,
    earliest_offer_business_days: 0,
    horizon: 10,
    horizon_unit: "days",
    self_bookable: false,
    offerable: true,
    where_offered: "either",
    varies: [],
    when: week(),
    when_varies: false,
    ...over,
  }
}

function practice(data: PracticeService[], clinicians = [OWNER, COLLEAGUE]): PracticeServicesResponse {
  return { clinicians, data }
}

const OWN_SESSION = {
  id: "own_session",
  user_id: OWNER.user_id,
  name: "Session",
  default_fee_cents: 15000,
  duration_minutes: 50,
  cpt: null,
  audience: "existing",
  min_notice_hours: null,
  earliest_offer_business_days: 0,
  horizon: 10,
  horizon_unit: "days",
  self_bookable: false,
  offerable: true,
  where_offered: "either",
  created_at: null,
  updated_at: null,
}

async function openRow(name: RegExp = /^Intake/) {
  const user = userEvent.setup()
  renderWithProviders(<AppointmentTypesCard />)
  const title = await screen.findByText(name)
  await user.click(title)
  return user
}

const chip = (name: string) => within(screen.getByTestId("service-who")).getByRole("button", { name })

describe("Services, the practice view", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    isPracticeAdmin = true
    api.listOwn.mockResolvedValue({ data: [OWN_SESSION], total: 1, migrated: false })
    api.policy.mockResolvedValue({ min_notice_hours: 24, self_book_existing: false, self_book_new: false })
    api.clinicians.mockImplementation(() => Promise.resolve(service()))
    api.when.mockImplementation(() => Promise.resolve(service()))
    api.update.mockImplementation(() => Promise.resolve(service()))
  })

  it("shows one chip per clinician, by full name, and lists the practice's services, not the caller's own", async () => {
    api.listPractice.mockResolvedValue(practice([service()]))
    await openRow()

    expect(chip("Dana Reyes")).toHaveAttribute("aria-pressed", "true")
    expect(chip("Sam Ortiz")).toHaveAttribute("aria-pressed", "true")
    expect(screen.queryByText("Session")).not.toBeInTheDocument()
  })

  it("asks before taking a clinician off, and sends nothing until confirmed", async () => {
    api.listPractice.mockResolvedValue(practice([service()]))
    const user = await openRow()

    await user.click(chip("Sam Ortiz"))
    const dialog = await screen.findByRole("dialog")
    expect(within(dialog).getByText("Stop offering Intake with Sam Ortiz?")).toBeInTheDocument()
    expect(within(dialog).getByText("Appointments already booked keep their time and label.")).toBeInTheDocument()
    expect(api.clinicians).not.toHaveBeenCalled()

    await user.click(within(dialog).getByRole("button", { name: "Stop offering" }))
    await waitFor(() =>
      expect(api.clinicians).toHaveBeenCalledWith({ name: "Intake", minutes: 60 }, [OWNER.user_id], undefined)
    )
  })

  it("says how many upcoming appointments stay booked, and keeps them on the second confirm", async () => {
    api.listPractice.mockResolvedValue(practice([service()]))
    api.clinicians.mockRejectedValueOnce(
      new ApiError("UPCOMING_APPOINTMENTS", "Clients have upcoming appointments of this service", { count: 3 }, 409)
    )
    const user = await openRow()

    await user.click(chip("Sam Ortiz"))
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop offering" }))
    expect(
      await screen.findByText("Sam Ortiz has 3 upcoming Intake appointments. They stay booked, with their time and label.")
    ).toBeInTheDocument()

    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Stop offering" }))
    await waitFor(() =>
      expect(api.clinicians).toHaveBeenLastCalledWith({ name: "Intake", minutes: 60 }, [OWNER.user_id], "keep")
    )
  })

  it("turns a clinician on at once, and the last one offering it cannot be turned off", async () => {
    api.listPractice.mockResolvedValue(practice([service({ offered_by: [OWNER.user_id], type_ids: { [OWNER.user_id]: "t_owner" } })]))
    const user = await openRow()

    expect(chip("Dana Reyes")).toBeDisabled()
    await user.click(chip("Sam Ortiz"))
    await waitFor(() =>
      expect(api.clinicians).toHaveBeenCalledWith(
        { name: "Intake", minutes: 60 },
        [OWNER.user_id, COLLEAGUE.user_id],
        undefined
      )
    )
  })

  it("shows Varies for a field whose copies differ", async () => {
    api.listPractice.mockResolvedValue(
      practice([service({ default_fee_cents: null, cpt: null, where_offered: null, varies: ["default_fee_cents", "cpt", "where_offered"] })])
    )
    await openRow()

    expect(screen.getByText(/Fee varies by clinician/)).toBeInTheDocument()
    expect(screen.getAllByPlaceholderText("Varies")).toHaveLength(2)
    const where = screen.getByRole("radiogroup", { name: "Where it happens" })
    expect(within(where).queryByRole("radio", { checked: true })).not.toBeInTheDocument()
    expect(screen.getByText("Where it happens").textContent).toContain("Varies")
  })

  it("asks before giving every clinician one fee when their fees differ", async () => {
    api.listPractice.mockResolvedValue(practice([service({ default_fee_cents: null, varies: ["default_fee_cents"] })]))
    api.update.mockRejectedValueOnce(new ApiError("FEE_VARIES", "Clinicians charge different fees", { copies: [] }, 409))
    const user = await openRow()

    const fee = screen.getByPlaceholderText("Varies")
    await user.type(fee, "199.50")
    await user.tab()
    const dialog = await screen.findByRole("dialog")
    expect(api.update).toHaveBeenCalledTimes(1)
    expect(api.update).toHaveBeenLastCalledWith(
      { name: "Intake", minutes: 60 },
      { default_fee_cents: 19950, confirm: false }
    )

    expect(within(dialog).getByText("Set one fee for Intake?")).toBeInTheDocument()
    expect(within(dialog).getByText("Everyone who offers it will charge $199.50.")).toBeInTheDocument()
    await user.click(within(dialog).getByRole("button", { name: "Use this fee" }))
    await waitFor(() =>
      expect(api.update).toHaveBeenLastCalledWith(
        { name: "Intake", minutes: 60 },
        { default_fee_cents: 19950, confirm: true }
      )
    )
  })

  it("says a fee of nothing as free when it asks", async () => {
    api.listPractice.mockResolvedValue(practice([service({ default_fee_cents: null, varies: ["default_fee_cents"] })]))
    api.update.mockRejectedValueOnce(new ApiError("FEE_VARIES", "Clinicians charge different fees", { copies: [] }, 409))
    const user = await openRow()

    await user.type(screen.getByPlaceholderText("Varies"), "0")
    await user.tab()
    const dialog = await screen.findByRole("dialog")
    expect(within(dialog).getByText("Everyone who offers it will offer it free.")).toBeInTheDocument()
  })

  it("says when differs by clinician, and Set for everyone saves one week for all", async () => {
    api.listPractice.mockResolvedValue(practice([service({ when: null, when_varies: true })]))
    const user = await openRow()

    expect(screen.getByText("Different for each clinician.")).toBeInTheDocument()
    await user.click(screen.getByRole("button", { name: "Set for everyone" }))
    expect(api.when).not.toHaveBeenCalled()

    await user.click(screen.getByRole("radio", { name: "Whenever each clinician is working" }))
    await waitFor(() => expect(api.when).toHaveBeenCalledWith({ name: "Intake", minutes: 60 }, week()))
  })

  it("deletes the service for everyone, saying how many upcoming appointments stay booked", async () => {
    api.listPractice.mockResolvedValue(practice([service()]))
    api.remove
      .mockRejectedValueOnce(new ApiError("UPCOMING_APPOINTMENTS", "Upcoming", { count: 1 }, 409))
      .mockResolvedValueOnce(undefined)
    const user = await openRow()

    await user.click(screen.getByRole("button", { name: "Delete service" }))
    const dialog = await screen.findByRole("dialog")
    expect(dialog).toHaveTextContent("It's removed for everyone who offers it.")
    await user.click(within(dialog).getByRole("button", { name: "Delete service" }))
    expect(await within(dialog).findByText(/Intake has 1 upcoming appointment\. It stays booked/)).toBeInTheDocument()
    expect(api.remove).toHaveBeenLastCalledWith({ name: "Intake", minutes: 60 }, undefined)

    await user.click(within(dialog).getByRole("button", { name: "Delete service" }))
    await waitFor(() => expect(api.remove).toHaveBeenLastCalledWith({ name: "Intake", minutes: 60 }, "keep"))
  })

  it("adds a new service offered by the caller", async () => {
    api.listPractice.mockResolvedValue(practice([service()], [COLLEAGUE, OWNER]))
    api.create.mockResolvedValue(service({ name: "New service", duration_minutes: 50 }))
    const user = await openRow()

    await user.click(screen.getByRole("button", { name: "Add a service" }))
    await waitFor(() =>
      expect(api.create).toHaveBeenCalledWith(expect.objectContaining({ name: "New service", user_ids: [OWNER.user_id] }))
    )
  })

  it("keeps a practice of one clinician on the caller's own services", async () => {
    api.listPractice.mockResolvedValue(practice([service()], [OWNER]))
    await openRow(/^Session/)

    expect(screen.queryByTestId("service-who")).not.toBeInTheDocument()
    expect(screen.queryByText(/^Intake/)).not.toBeInTheDocument()
  })

  it("keeps a clinician who is not an admin on their own services, and never asks for the practice's", async () => {
    isPracticeAdmin = false
    await openRow(/^Session/)

    expect(screen.queryByTestId("service-who")).not.toBeInTheDocument()
    expect(api.listPractice).not.toHaveBeenCalled()
  })
})
