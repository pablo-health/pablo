// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { Locator, Page } from "@playwright/test"

/** A section's link in the sidebar's chart menu, shown inside a client's chart. */
export function chartMenuLink(page: Page, name: string | RegExp): Locator {
  return page.getByRole("navigation", { name: "Chart" }).getByRole("link", { name })
}
