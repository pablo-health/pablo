// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.
// THROWAWAY: screenshots of the painted week for pablo#2331. Never merge.

import type { Page } from "@playwright/test"
import { test, expect } from "../fixtures/auth"
import type { ApiClient } from "../fixtures/api"
import { BROWSER_TIME_ZONE } from "../fixtures/clock"
import { signInToFreshPractice } from "../fixtures/freshPractice"
import { giveAvailabilityRule, type AvailabilityRule } from "../fixtures/scenarios"

test.describe.configure({ mode: "serial", retries: 0 })

type Office = { id: string; name: string; archived_at: string | null }

async function office(api: ApiClient, name: string): Promise<Office> {
  const { data } = await api.get<{ data: Office[] }>("/api/practice/locations")
  return data.find((o) => o.name === name) ?? api.post<Office>("/api/practice/locations", { name })
}

async function drag(page: Page, day: number, fromMinute: number, toMinute: number): Promise<void> {
  const from = await page.getByTestId(`cell-${day}-${fromMinute}`).boundingBox()
  const to = await page.getByTestId(`cell-${day}-${toMinute}`).boundingBox()
  if (!from || !to) throw new Error("cell not on screen")
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
  await page.mouse.down()
  await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 5 })
  await page.mouse.up()
}

function isoDaysAhead(days: number): string {
  const d = new Date()
  d.setUTCDate(d.getUTCDate() + days)
  return d.toISOString().slice(0, 10)
}

test("painted week screenshots", async ({ browser }, testInfo) => {
  const { page, context, api } = await signInToFreshPractice(browser, "week", { timezoneId: BROWSER_TIME_ZONE })
  const shot = async (name: string, p: Page = page, width = 1440) => {
    // The shell scrolls inside a container, so fullPage alone stops at the fold.
    for (let i = 0; i < 2; i++) {
      const h = await p.evaluate(() => Math.max(...Array.from(document.querySelectorAll("*")).map((e) => e.scrollHeight)))
      await p.setViewportSize({ width, height: Math.min(Math.max(h, 900), 5000) })
      await p.waitForTimeout(400)
    }
    await p.screenshot({ path: testInfo.outputPath(`${name}.png`), fullPage: true })
    await p.setViewportSize({ width, height: 900 })
  }
  const open = async () => {
    await page.goto("/dashboard/settings/availability")
    await expect(page.getByTestId("painted-week")).toBeVisible()
  }
  try {
    await page.setViewportSize({ width: 1440, height: 900 })
    await api.put("/api/availability/week", { repeats: "every_week", blocks: [] })
    const { data: rules } = await api.get<{ data: AvailabilityRule[] }>("/api/availability/rules")
    for (const rule of rules) await api.delete(`/api/availability/rules/${rule.id}`)
    const west = await office(api, "Westside office")
    const mid = await office(api, "Midtown office")

    // 1. Empty week.
    await open()
    await expect(page.getByRole("button", { name: "Set Monday to Friday, 9 to 5" })).toBeVisible()
    await shot("1-empty-week")

    // 2. Two offices and Video, lunch gap on Monday and Wednesday.
    const o = (day: number, start: string, end: string, id: string) => ({
      day_of_week: day, start, end, place: "office", location_id: id,
    })
    const v = (day: number, start: string, end: string) => ({ day_of_week: day, start, end, place: "video" })
    const blocks = [
      o(0, "09:00", "12:00", west.id), o(0, "13:00", "17:00", mid.id),
      v(1, "10:00", "16:00"),
      o(2, "09:00", "12:00", west.id), v(2, "13:00", "17:00"),
      o(3, "10:00", "18:00", mid.id),
      v(4, "09:00", "13:00"),
    ]
    await api.put("/api/availability/week", { repeats: "every_week", blocks })
    await open()
    await shot("2-painted-week")

    // 4. Unsaved changes: paint Friday afternoon in Westside.
    await page.getByRole("radio", { name: "Westside office" }).click()
    await drag(page, 4, 14 * 60, 16 * 60 + 30)
    await expect(page.getByText("You have changes that aren't saved.")).toBeVisible()
    await shot("4-unsaved-changes")
    await page.getByRole("button", { name: "Discard" }).click()

    // 5. A flexible break band.
    await giveAvailabilityRule(api, "floating_block", {
      label: "Lunch", duration_minutes: 30, window_start: "11:00", window_end: "14:00", days_of_week: [1, 3],
    })
    await open()
    await expect(page.getByTestId("painted-day-1").getByText("Lunch, 30 min")).toBeVisible()
    await shot("5-flexible-break")

    // 3. A closed office: Saturday morning in an office that is then closed.
    const east = await office(api, "Eastside office")
    await api.put("/api/availability/week", {
      repeats: "every_week", blocks: [...blocks, o(5, "09:00", "13:00", east.id)],
    })
    await api.post(`/api/practice/locations/${east.id}/archive`, {})
    await open()
    await shot("3-closed-office")

    // 7. Time off and More options open.
    await giveAvailabilityRule(api, "block_date_range", { start_date: isoDaysAhead(30), end_date: isoDaysAhead(37) })
    await open()
    await page.getByTestId("availability-more-options").locator("summary").click()
    await expect(page.getByText("Limits & buffers")).toBeVisible()
    await shot("7-time-off-more-options")

    // 6. Phone width, day editor open, in a real mobile context.
    const phone = await signInToFreshPractice(browser, "week", {
      timezoneId: BROWSER_TIME_ZONE, viewport: { width: 375, height: 812 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2,
    } as { timezoneId: string })
    try {
      await phone.page.goto("/dashboard/settings/availability")
      await expect(phone.page.getByRole("button", { name: "Edit Monday" })).toBeVisible()
      await phone.page.getByRole("button", { name: "Edit Monday" }).click()
      await shot("6-phone-day-editor", phone.page, 375)
    } finally {
      await phone.context.close()
    }
  } finally {
    await context.close()
  }
  // The e2e workflow uploads test-results only on failure.
  expect("screenshots taken", "deliberate failure so CI uploads the PNGs").toBe("uploaded")
})
