// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * An appointment type's booking window, set in Settings > Scheduling, is kept:
 * "4 hours" and "2 months" save as 4 hours and 60 calendar days, and read back
 * the same after a reload.
 */

import { test, expect } from "../fixtures/soloClinician"
import { giveBookableType } from "../fixtures/scenarios"
import type { Page } from "@playwright/test"

const SETTINGS_URL = "/dashboard/settings/services"

interface SavedType {
  id: string
  min_notice_hours: number | null
  horizon: number
  horizon_unit: string
}

async function openRow(page: Page, name: string) {
  const row = page.getByRole("listitem").filter({ hasText: name })
  await row.getByRole("button", { name: "Expand" }).click()
  return row
}

test.describe("Appointment type booking window", () => {
  test("4 hours and 2 months are saved and shown again after a reload", async ({ solo: { api, page } }) => {
    const type = await giveBookableType(api, { name: `Window ${Date.now().toString(36)}` })
    try {
      await page.goto(SETTINGS_URL)
      let row = await openRow(page, type.name)

      await row.getByRole("combobox", { name: "As soon as: unit" }).click()
      await page.getByRole("option", { name: "hours" }).click()
      const soon = row.getByRole("spinbutton", { name: "As soon as: number" })
      await soon.fill("4")
      await soon.press("Enter")

      const ahead = row.getByRole("spinbutton", { name: "As far ahead as: number" })
      await ahead.fill("2")
      await ahead.press("Enter")
      await row.getByRole("combobox", { name: "As far ahead as: unit" }).click()
      await page.getByRole("option", { name: "months" }).click()

      await expect
        .poll(async () => {
          const { data } = await api.get<{ data: SavedType[] }>("/api/appointment-types")
          const saved = data.find((t) => t.id === type.id)
          return [saved?.min_notice_hours, saved?.horizon, saved?.horizon_unit]
        })
        .toEqual([4, 60, "days"])

      await page.reload()
      row = await openRow(page, type.name)
      await expect(row.getByRole("spinbutton", { name: "As soon as: number" })).toHaveValue("4")
      await expect(row.getByRole("combobox", { name: "As soon as: unit" })).toHaveText("hours")
      await expect(row.getByRole("spinbutton", { name: "As far ahead as: number" })).toHaveValue("2")
      await expect(row.getByRole("combobox", { name: "As far ahead as: unit" })).toHaveText("months")
    } finally {
      await api.delete(`/api/appointment-types/${type.id}`).catch(() => undefined)
    }
  })
})
