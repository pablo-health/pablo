// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The practice owner opens a colleague's week under "Whose week", paints it
 * and saves, and the colleague then sees that week as their own. A clinician
 * who is neither owner nor admin has no such menu.
 *
 * What only the real stack can prove: the owner's save is written as the
 * colleague's rows in the practice's own schema, under row security, and the
 * colleague's own session reads them back. Who may ask and the 403/404 order
 * are covered by the backend's access tests.
 */

import type { Page } from "@playwright/test"
import { test, expect } from "../fixtures/auth"
import { ApiClient, ensureEmulatorUser } from "../fixtures/api"
import { BROWSER_TIME_ZONE } from "../fixtures/clock"
import { signInAs, signInToFreshPractice } from "../fixtures/freshPractice"

const COLLEAGUE = {
  email: "e2e-fresh-whose-week-colleague@example.com",
  password: "E2e-fresh-whose-week-colleague-password-long-enough",
}

type Week = { user_id: string; blocks: unknown[] }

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

test("the owner paints a colleague's week, and the colleague sees it as their own", async ({ browser }) => {
  const owner = await signInToFreshPractice(browser, "whose-week", { timezoneId: BROWSER_TIME_ZONE })
  await ensureEmulatorUser(COLLEAGUE.email, COLLEAGUE.password)
  const colleagueApi = await ApiClient.forUser(COLLEAGUE.email, COLLEAGUE.password)
  const colleagueId = (await colleagueApi.get<Week>("/api/availability/week")).user_id
  let colleague: Awaited<ReturnType<typeof signInAs>> | null = null
  try {
    // A retried run starts both weeks empty again.
    await owner.api.put(`/api/availability/week?user_id=${colleagueId}`, { repeats: "every_week", blocks: [] })
    await owner.api.put("/api/availability/week", { repeats: "every_week", blocks: [] })
    const { data: clinicians } = await owner.api.get<{ data: { user_id: string; name: string }[] }>(
      "/api/availability/week/clinicians",
    )
    const name = clinicians.find((c) => c.user_id === colleagueId)?.name
    expect(name, "the colleague is listed under Whose week").toBeTruthy()

    await owner.page.goto("/dashboard/settings/availability")
    await owner.page.getByRole("combobox", { name: "Whose week" }).click()
    await owner.page.getByRole("option", { name: name! }).click()
    await expect(owner.page.getByText(`${name}'s week`)).toBeVisible()
    await expect(owner.page.getByText(/^Times are in /)).toBeVisible()

    await drag(owner.page, 1, 10 * 60, 11 * 60 + 30)
    await owner.page.getByRole("button", { name: "Save week" }).click()
    await expect(owner.page.getByText("Saved.")).toBeVisible()
    expect((await owner.api.get<Week>("/api/availability/week")).blocks, "the owner's own week is untouched").toEqual(
      [],
    )

    colleague = await signInAs(browser, COLLEAGUE.email, COLLEAGUE.password, { timezoneId: BROWSER_TIME_ZONE })
    await colleague.page.goto("/dashboard/settings/availability")
    await expect(colleague.page.getByTestId("day-line-1")).toHaveText(/Tuesday: 10:00 AM – 12:00 PM/)
    await expect(colleague.page.getByText("Your week", { exact: true })).toBeVisible()
    await expect(colleague.page.getByRole("combobox", { name: "Whose week" })).toHaveCount(0)
  } finally {
    await colleague?.context.close()
    await owner.context.close()
  }
})
