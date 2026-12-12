// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Billing works like a client's chart: opening it turns the sidebar into the
 * Billing menu, each item shows its own page, a refresh or a deep link keeps
 * the item selected, and Main menu goes back. A practice that takes self-pay
 * clients only gets the short menu. Old addresses land on their new item.
 */

import { expect, test } from "../fixtures/auth"
import { billingMenuLink } from "../fixtures/billing"

const PREFERENCES = "/api/users/me/preferences"

// [label, path]; the panel's title is its label, except Billing setup, which is the setup wizard.
const FULL_MENU: [string, string][] = [
  ["Unbilled visits", "/dashboard/billing/unbilled"],
  ["Claims", "/dashboard/billing/claims"],
  ["Payments from payers", "/dashboard/billing/payments"],
  ["Client balances", "/dashboard/billing/balances"],
  ["Eligibility", "/dashboard/billing/eligibility"],
  ["Reports", "/dashboard/billing/reports"],
  ["Billing setup", "/dashboard/billing/setup"],
  ["Insurance payers", "/dashboard/billing/setup/payers"],
  ["Practice identity", "/dashboard/billing/setup/identity"],
  ["Billing contact", "/dashboard/billing/setup/contact"],
  ["Credentialing", "/dashboard/billing/setup/credentialing"],
]
const SELF_PAY_MENU = ["Unbilled visits", "Client balances", "Reports", "Billing setup", "Practice identity"]

const escape = (path: string) => path.replace(/[/]/g, "\\/")

// One clinician serves every spec, and a self-pay-only answer hides claims work.
test.afterEach(async ({ api }) => {
  await api.request("PUT", PREFERENCES, { billing_setup_state: null })
})

test("the Billing menu moves between its items and back to the main menu", async ({
  signedInPage: page,
  api,
}) => {
  await api.request("PUT", PREFERENCES, { billing_setup_state: null })

  await page.goto("/dashboard")
  await page
    .getByRole("navigation", { name: "Main navigation" })
    .getByRole("link", { name: "Billing", exact: true })
    .click()
  await expect(page).toHaveURL(/\/dashboard\/billing$/)

  const menu = page.getByRole("navigation", { name: "Billing", exact: true })
  await expect(menu).toBeVisible()
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toHaveCount(0)
  await expect(billingMenuLink(page, "Unbilled visits")).toHaveAttribute("aria-current", "page")
  await expect(page.getByRole("tablist")).toHaveCount(0)
  await expect(menu.getByRole("link")).toHaveText(["Main menu", ...FULL_MENU.map(([label]) => label)])

  for (const [label, path] of FULL_MENU) {
    await billingMenuLink(page, label).click()
    await expect(page).toHaveURL(new RegExp(`${escape(path)}$`))
    await expect(billingMenuLink(page, label)).toHaveAttribute("aria-current", "page")
    if (label !== "Billing setup") {
      await expect(page.getByRole("heading", { level: 1, name: label, exact: true })).toBeVisible()
    }
    await expect(page.getByRole("tablist")).toHaveCount(0)
  }

  await page.reload()
  await expect(billingMenuLink(page, "Credentialing")).toHaveAttribute("aria-current", "page")

  await page.goto("/dashboard/billing/payments")
  await expect(billingMenuLink(page, "Payments from payers")).toHaveAttribute("aria-current", "page")
  await expect(page.getByRole("heading", { level: 1, name: "Payments from payers" })).toBeVisible()

  await menu.getByRole("link", { name: "Main menu" }).click()
  await expect(page).toHaveURL(/\/dashboard$/)
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible()
  await expect(page.getByRole("navigation", { name: "Billing", exact: true })).toHaveCount(0)
})

test("old addresses land on their item in the Billing menu", async ({ signedInPage: page, api }) => {
  await api.request("PUT", PREFERENCES, { billing_setup_state: null })

  await page.goto("/dashboard/billing?tab=remittances")
  await expect(page).toHaveURL(/\/dashboard\/billing\/payments$/)
  await expect(billingMenuLink(page, "Payments from payers")).toHaveAttribute("aria-current", "page")

  await page.goto("/dashboard/settings/insurance")
  await expect(page).toHaveURL(/\/dashboard\/billing\/setup\/payers$/)
  await expect(billingMenuLink(page, "Insurance payers")).toHaveAttribute("aria-current", "page")
})

test("a practice that takes self-pay clients only sees the short menu", async ({
  signedInPage: page,
  api,
}) => {
  await api.request("PUT", PREFERENCES, { billing_setup_state: ["self_pay"] })

  await page.goto("/dashboard/billing")
  const menu = page.getByRole("navigation", { name: "Billing", exact: true })
  // The list fills in once the practice's answer is in; the short one is final.
  await expect(menu.getByRole("link")).toHaveText(["Main menu", ...SELF_PAY_MENU])
  await expect(menu.getByRole("heading", { name: "Coverage" })).toHaveCount(0)

  await billingMenuLink(page, "Client balances").click()
  await expect(page).toHaveURL(/\/dashboard\/billing\/balances$/)
  await expect(page.getByRole("heading", { level: 1, name: "Client balances" })).toBeVisible()

  // The short menu also shows while the answer loads; the refused address proves it arrived.
  await page.goto("/dashboard/billing/claims")
  await expect(page.getByText("This page could not be found.")).toBeVisible()
})
