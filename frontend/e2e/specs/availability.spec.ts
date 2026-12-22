// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { Page } from "@playwright/test"
import { test, expect } from "../fixtures/auth"
import type { ApiClient } from "../fixtures/api"
import { BROWSER_TIME_ZONE } from "../fixtures/clock"
import { signInToFreshPractice } from "../fixtures/freshPractice"
import { giveAvailabilityRule, markCalendarSetupComplete, type AvailabilityRule } from "../fixtures/scenarios"

// One practice of its own: saving a week replaces all of a clinician's hours,
// so these run one at a time and each starts from an empty week.
test.describe.configure({ mode: "serial" })

type Slots = { slots: Array<{ start: string; end: string }> }
type Office = { id: string; name: string; archived_at: string | null }

function nextMonday(): string {
  const date = new Date()
  date.setUTCDate(date.getUTCDate() + ((1 - date.getUTCDay() + 7) % 7 || 7))
  return date.toISOString().slice(0, 10)
}

async function emptyWeek(api: ApiClient): Promise<void> {
  await api.put("/api/availability/week", { repeats: "every_week", blocks: [] })
  const { data: rules } = await api.get<{ data: AvailabilityRule[] }>("/api/availability/rules")
  for (const rule of rules.filter((r) => r.rule_type === "floating_block")) {
    await api.delete(`/api/availability/rules/${rule.id}`)
  }
}

/** The named office, made the first time it is asked for. */
async function office(api: ApiClient, name: string): Promise<Office> {
  const { data } = await api.get<{ data: Office[] }>("/api/practice/locations")
  return data.find((o) => o.name === name) ?? api.post<Office>("/api/practice/locations", { name })
}

/** Press on one half-hour cell, drag to another and let go. */
async function drag(page: Page, day: number, fromMinute: number, toMinute: number): Promise<void> {
  const from = await page.getByTestId(`cell-${day}-${fromMinute}`).boundingBox()
  const to = await page.getByTestId(`cell-${day}-${toMinute}`).boundingBox()
  if (!from || !to) throw new Error("cell not on screen")
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
  await page.mouse.down()
  await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 5 })
  await page.mouse.up()
}

test("hours with a lunch block show the same gap on the week and on the calendar, with nothing to save", async ({
  browser,
}) => {
  const { page, context, api } = await signInToFreshPractice(browser, "week", { timezoneId: BROWSER_TIME_ZONE })
  try {
    await emptyWeek(api)
    await giveAvailabilityRule(api, "working_hours", { day_of_week: 0, start: "09:00", end: "17:00" })
    await giveAvailabilityRule(api, "block_time_range", { start: "12:00", end: "13:00" })

    await page.goto("/dashboard/settings/availability")
    await expect(page.getByTestId("day-line-0")).toHaveText(
      /Monday: 9:00 AM – 12:00 PM .+, 1:00 PM – 5:00 PM /,
    )
    await expect(page.getByText("You have changes that aren't saved.")).toHaveCount(0)

    await markCalendarSetupComplete(api)
    await page.goto("/dashboard/calendar")
    const column = page.getByLabel(/^Monday .* schedule\./)
    await expect(column).toBeVisible()
    const gaps = await column
      .getByTestId("off-hours")
      .evaluateAll((els) =>
        els.map((el) => Number(el.getAttribute("data-end-min")) - Number(el.getAttribute("data-start-min"))),
      )
    expect(gaps).toContain(60)
  } finally {
    await context.close()
  }
})

test("painting Monday in two offices saves both, and no time between them is offered", async ({ browser }) => {
  const { page, context, api } = await signInToFreshPractice(browser, "week", { timezoneId: BROWSER_TIME_ZONE })
  try {
    await emptyWeek(api)
    await office(api, "Westside office")
    await office(api, "Midtown office")

    await page.goto("/dashboard/settings/availability")
    await page.getByRole("radio", { name: "Westside office" }).click()
    await drag(page, 0, 9 * 60, 11 * 60 + 30)
    await page.getByRole("radio", { name: "Midtown office" }).click()
    await drag(page, 0, 13 * 60, 16 * 60 + 30)
    await expect(page.getByText("You have changes that aren't saved.")).toBeVisible()
    await page.getByRole("button", { name: "Save week" }).click()
    await expect(page.getByText("Saved.")).toBeVisible()

    await page.reload()
    await expect(page.getByTestId("day-line-0")).toHaveText(
      /Monday: 9:00 AM – 12:00 PM Westside office, 1:00 PM – 5:00 PM Midtown office/,
    )

    const { timezone } = await api.get<{ timezone: string }>("/api/availability/week")
    const { slots } = await api.get<Slots>(`/api/availability/slots?date=${nextMonday()}&duration=50`)
    expect(slots.length).toBeGreaterThan(0)
    const wall = (iso: string) =>
      new Intl.DateTimeFormat("en-GB", { timeZone: timezone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(
        new Date(iso),
      )
    const inTheGap = slots.filter((s) => wall(s.end) > "12:00" && wall(s.start) < "13:00")
    expect(inTheGap).toEqual([])
  } finally {
    await context.close()
  }
})

test("on a phone the day editor changes the week and stays inside the card", async ({ browser }) => {
  const { page, context, api } = await signInToFreshPractice(browser, "week", { timezoneId: BROWSER_TIME_ZONE })
  try {
    await emptyWeek(api)
    await giveAvailabilityRule(api, "working_hours", { day_of_week: 1, start: "09:00", end: "17:00" })
    await page.setViewportSize({ width: 375, height: 812 })
    await page.goto("/dashboard/settings/availability")

    await page.getByRole("button", { name: "Edit Tuesday" }).click()
    await page.getByLabel("Tuesday hours 1 end").fill("15:30")
    await page.getByRole("button", { name: "Save week" }).click()
    await expect(page.getByText("Saved.")).toBeVisible()
    await expect(page.getByTestId("day-line-1")).toContainText("Tuesday: 9:00 AM – 3:30 PM")

    const spill = await page.getByTestId("day-line-1").evaluate((line) => {
      const card = line.closest("section") ?? line.parentElement!
      const right = card.getBoundingClientRect().right
      return Array.from(line.querySelectorAll("*"))
        .filter((el) => el.getBoundingClientRect().right > right + 1)
        .map((el) => el.outerHTML.slice(0, 80))
    })
    expect(spill).toEqual([])
  } finally {
    await context.close()
  }
})

test("a flexible break shows on the week with its label", async ({ browser }) => {
  const { page, context, api } = await signInToFreshPractice(browser, "week", { timezoneId: BROWSER_TIME_ZONE })
  try {
    await emptyWeek(api)
    await giveAvailabilityRule(api, "working_hours", { day_of_week: 2, start: "09:00", end: "17:00" })
    await giveAvailabilityRule(api, "floating_block", {
      label: "Lunch",
      duration_minutes: 30,
      window_start: "11:00",
      window_end: "13:00",
      days_of_week: [2],
    })

    await page.goto("/dashboard/settings/availability")
    await expect(page.getByTestId("painted-day-2").getByText("Lunch, 30 min")).toBeVisible()
    await expect(page.getByTestId("painted-day-1").getByTestId("painted-band")).toHaveCount(0)
  } finally {
    await context.close()
  }
})
