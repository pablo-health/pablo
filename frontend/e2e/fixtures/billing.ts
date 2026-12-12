// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { Locator, Page } from "@playwright/test"

/** An item's link in the sidebar's Billing menu, shown on every Billing page. */
export function billingMenuLink(page: Page, name: string): Locator {
  return page.getByRole("navigation", { name: "Billing", exact: true }).getByRole("link", { name, exact: true })
}
