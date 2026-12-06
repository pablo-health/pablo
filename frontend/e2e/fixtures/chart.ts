// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { expect, type Locator, type Page } from "@playwright/test"

/** A section's link in the sidebar's chart menu, shown inside a client's chart. */
export function chartMenuLink(page: Page, name: string | RegExp): Locator {
  return page.getByRole("navigation", { name: "Chart" }).getByRole("link", { name })
}

/** Opens the chart's details card if it is folded. The browser remembers it for later charts and reloads. */
export async function openChartDetails(page: Page): Promise<void> {
  const toggle = page.getByTestId("chart-details-toggle")
  if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click()
  await expect(page.getByTestId("chart-details")).toBeVisible()
}
