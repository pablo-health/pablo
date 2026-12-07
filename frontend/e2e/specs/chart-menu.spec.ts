// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Inside a client's chart the sidebar is the chart's menu. A clinician opens
 * a client, moves between sections from it, refreshes and stays put, and goes
 * back to the client list, where the main menu is again. Above the open
 * section sits one overview strip; folded, the section is all that is below it.
 */

import { test, expect } from "../fixtures/auth"
import { chartMenuLink, openChartDetails } from "../fixtures/chart"
import { givePatient } from "../fixtures/scenarios"

test("the chart menu moves between sections and back to all clients", async ({
  signedInPage: page,
  api,
}) => {
  const patient = await givePatient(api)
  const name = `${patient.first_name} ${patient.last_name}`

  await page.goto("/dashboard/patients")
  await page.getByPlaceholder("Search clients...").fill(patient.last_name)
  await page.getByText(name, { exact: true }).click()
  await expect(page).toHaveURL(new RegExp(`/dashboard/patients/${patient.id}$`))

  const menu = page.getByRole("navigation", { name: "Chart" })
  await expect(menu.getByText(name, { exact: true })).toBeVisible()
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toHaveCount(0)
  await expect(page.getByRole("tablist")).toHaveCount(0)
  await expect(chartMenuLink(page, /^Notes/)).toHaveAttribute("aria-current", "page")

  for (const section of ["Problems", "Medications", "Intake", "Billing"]) {
    await chartMenuLink(page, new RegExp(`^${section}`)).click()
    await expect(page).toHaveURL(new RegExp(`\\?tab=${section.toLowerCase()}$`))
    await expect(page.getByRole("region", { name: section, exact: true })).toBeVisible()
    await expect(chartMenuLink(page, new RegExp(`^${section}`))).toHaveAttribute(
      "aria-current",
      "page",
    )
  }

  await page.reload()
  await expect(page.getByRole("region", { name: "Billing", exact: true })).toBeVisible()
  await expect(chartMenuLink(page, /^Billing/)).toHaveAttribute("aria-current", "page")

  await menu.getByRole("link", { name: "All clients" }).click()
  await expect(page).toHaveURL(/\/dashboard\/patients$/)
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible()
  await expect(page.getByRole("navigation", { name: "Chart" })).toHaveCount(0)
})

test("a chosen section is all that sits under the folded overview strip", async ({
  signedInPage: page,
  api,
}) => {
  const patient = await givePatient(api)
  // A solo practice has no Clinicians card; client-transfer covers it in the strip.
  const overview = ["client-preferences", "client-tasks"]

  await page.goto(`/dashboard/patients/${patient.id}`)
  const toggle = page.getByTestId("chart-details-toggle")
  await expect(toggle).toHaveAttribute("aria-expanded", "false")
  await expect(page.getByRole("region", { name: "Notes", exact: true })).toBeVisible()
  await expect(page.getByTestId("chart-actions").getByRole("button", { name: /new note/i })).toBeVisible()

  for (const section of ["Problems", "Medications"]) {
    await chartMenuLink(page, new RegExp(`^${section}`)).click()
    const region = page.getByRole("region", { name: section, exact: true })
    await expect(region).toBeVisible()
    // Right under the strip, not below a stack of blocks.
    const box = await region.boundingBox()
    expect(box?.y ?? Infinity).toBeLessThan(300)
    for (const id of overview) await expect(page.getByTestId(id)).toHaveCount(0)
  }

  await openChartDetails(page)
  for (const id of overview) await expect(page.getByTestId(id)).toBeVisible()
  await expect(page.getByRole("region", { name: "Medications", exact: true })).toBeVisible()

  await page.reload()
  await expect(toggle).toHaveAttribute("aria-expanded", "true")
  for (const id of ["chart-details", ...overview]) await expect(page.getByTestId(id)).toBeVisible()

  await toggle.click()
  await page.reload()
  await expect(toggle).toHaveAttribute("aria-expanded", "false")
  for (const id of overview) await expect(page.getByTestId(id)).toHaveCount(0)
})
