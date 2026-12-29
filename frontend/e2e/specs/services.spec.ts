// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings > Services: "Where it happens" on a service reaches the times the
 * engine offers for it, and a service's own rules show on it. The controls'
 * unit tests mock the saves; only the stack shows the writes land, the slot
 * list follows them, and rules made elsewhere read back on the service.
 */

import type { Page } from "@playwright/test"
import { test, expect } from "../fixtures/auth"
import type { ApiClient } from "../fixtures/api"

type WhereOffered = "in_person" | "video" | "either"

interface Service {
  id: string
  name: string
  where_offered: WhereOffered
}

interface Rule {
  id: string
}

interface RuleList {
  data: Rule[]
}

interface Slots {
  total: number
}

/** The first Monday at least a week out, and the Tuesday after it, as calendar dates. */
function nextMondayAndTuesday(): { monday: string; tuesday: string } {
  const day = new Date()
  day.setUTCHours(12, 0, 0, 0)
  day.setUTCDate(day.getUTCDate() + 7)
  while (day.getUTCDay() !== 1) day.setUTCDate(day.getUTCDate() + 1)
  const monday = day.toISOString().slice(0, 10)
  day.setUTCDate(day.getUTCDate() + 1)
  return { monday, tuesday: day.toISOString().slice(0, 10) }
}

async function intake(api: ApiClient): Promise<Service> {
  // Listing seeds Intake only into an empty list, and other specs add services to this clinician.
  const { data } = await api.get<{ data: Service[] }>("/api/appointment-types")
  const found = data.find((t) => t.name === "Intake")
  if (found) return found
  return api.post<Service>("/api/appointment-types", { name: "Intake", duration_minutes: 60, audience: "new" })
}

async function slotCount(api: ApiClient, date: string, serviceId: string): Promise<number> {
  const slots = await api.get<Slots>(`/api/availability/slots?date=${date}&appointment_type_id=${serviceId}`)
  return slots.total
}

// Anchored past the name: other specs leave services such as "Intake call x" on the worker.
async function expandIntake(page: Page): Promise<void> {
  await page.getByRole("button", { name: /^Intake \d+ min/, expanded: false }).click()
}

async function openIntake(page: Page): Promise<void> {
  await page.goto("/dashboard/settings/services")
  await expandIntake(page)
}

async function chooseWhere(page: Page, label: string, value: WhereOffered): Promise<void> {
  const saved = page.waitForResponse(
    (r) => r.request().method() === "PATCH" && r.url().includes("/api/appointment-types/"),
  )
  await page.getByRole("radiogroup", { name: "Where it happens" }).getByRole("radio", { name: label }).click()
  const response = await saved
  expect(response.ok()).toBe(true)
  expect(response.request().postDataJSON()).toEqual({ where_offered: value })
}

test.describe("Services", () => {
  const created: string[] = []
  let before: Service

  test.beforeEach(async ({ api }) => {
    before = await intake(api)
    // Monday is an office morning with no video from it; Tuesday a video morning.
    for (const params of [
      { day_of_week: 0, start: "09:00", end: "12:00", place: "office", video_from_office: false },
      { day_of_week: 1, start: "09:00", end: "12:00", place: "video" },
    ]) {
      const rule = await api.post<Rule>("/api/availability/rules", { rule_type: "working_hours", params })
      created.push(rule.id)
    }
  })

  test.afterEach(async ({ api }) => {
    for (const id of created.splice(0)) {
      await api.delete(`/api/availability/rules/${id}`).catch(() => undefined)
    }
    // The worker's clinician is shared with the rest of the suite.
    await api.patch(`/api/appointment-types/${before.id}`, { where_offered: before.where_offered })
  })

  test("the old Scheduling address opens Services", async ({ signedInPage: page }) => {
    await page.goto("/dashboard/settings/scheduling")

    await expect(page).toHaveURL(/\/dashboard\/settings\/services$/)
    await expect(page.getByRole("heading", { level: 1, name: "Services" })).toBeVisible()
    await expect(
      page.getByRole("complementary", { name: "Settings sections" }).getByRole("link", { name: "Services" }),
    ).toHaveAttribute("aria-current", "page")
  })

  test("an in-person service has no time in a video block, and the reverse", async ({
    api,
    signedInPage: page,
  }) => {
    const { monday, tuesday } = nextMondayAndTuesday()
    await openIntake(page)

    await chooseWhere(page, "In person", "in_person")
    expect(await slotCount(api, monday, before.id)).toBeGreaterThan(0)
    expect(await slotCount(api, tuesday, before.id)).toBe(0)

    await chooseWhere(page, "Video", "video")
    expect(await slotCount(api, monday, before.id)).toBe(0)
    expect(await slotCount(api, tuesday, before.id)).toBeGreaterThan(0)

    await chooseWhere(page, "Either", "either")
    expect(await slotCount(api, monday, before.id)).toBeGreaterThan(0)
    expect(await slotCount(api, tuesday, before.id)).toBeGreaterThan(0)

    await chooseWhere(page, "Video", "video")
    await page.reload()
    await expandIntake(page)
    await expect(
      page.getByRole("radiogroup", { name: "Where it happens" }).getByRole("radio", { name: "Video" }),
    ).toHaveAttribute("aria-checked", "true")
  })

  test("a service's own rules show on it, and Remove takes only the one asked", async ({
    api,
    signedInPage: page,
  }) => {
    const cap = await api.post<Rule>("/api/availability/rules", {
      rule_type: "max_per_week",
      params: { max: 2 },
      appointment_type_id: before.id,
    })
    const window = await api.post<Rule>("/api/availability/rules", {
      rule_type: "working_hours",
      params: { day_of_week: 2, start: "19:00", end: "21:00" },
      appointment_type_id: before.id,
      allow_other_types: false,
    })
    created.push(cap.id, window.id)

    // Neither is the practice's: the week and More rules show neither. The window is in the
    // evening, where no other spec gives hours, so other specs' Wednesday hours cannot hide it.
    await page.goto("/dashboard/settings/availability")
    await expect(page.getByTestId("day-line-2")).toContainText("Wednesday:")
    await expect(page.getByTestId("day-line-2")).not.toContainText("7:00 PM")
    await expect(page.getByText(/Max 2 (sessions|appointments) per week/)).toHaveCount(0)

    await openIntake(page)
    const when = page.getByTestId("service-when")
    await expect(
      when.getByRole("radiogroup", { name: "When it's offered" }).getByRole("radio", { name: "Only at certain times" }),
    ).toHaveAttribute("aria-checked", "true")
    const wednesday = when.getByTestId("service-when-Wednesday")
    await expect(wednesday.getByRole("radio", { name: "Set times" })).toHaveAttribute("aria-checked", "true")
    await expect(wednesday.getByRole("combobox", { name: "Wednesday from" })).toHaveText("7:00 PM")
    await expect(wednesday.getByRole("checkbox", { name: "Keep this time for Intake only" })).toBeChecked()

    const limits = page.getByTestId("service-own-limits")
    await expect(limits.getByText("Your limits for this service")).toBeVisible()
    await expect(limits.getByRole("listitem")).toHaveCount(1)
    await limits.getByRole("listitem").filter({ hasText: /Max 2 (sessions|appointments) per week/ })
      .getByRole("button", { name: "Remove" }).click()
    await expect(limits).toHaveCount(0)

    const { data: rules } = await api.get<RuleList>("/api/availability/rules")
    expect(rules.map((r) => r.id)).toContain(window.id)
    expect(rules.map((r) => r.id)).not.toContain(cap.id)
  })
})
