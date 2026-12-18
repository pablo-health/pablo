// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings > Services: "Where it happens" on a service reaches the times the
 * engine offers for it. The control's unit test mocks the save; only the
 * stack shows the PATCH lands and the slot list then follows the place.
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
  // Listing seeds the default services (Session, Consultation, Intake).
  const { data } = await api.get<{ data: Service[] }>("/api/appointment-types")
  const found = data.find((t) => t.name === "Intake")
  if (!found) throw new Error("the default Intake service was not seeded")
  return found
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
})
