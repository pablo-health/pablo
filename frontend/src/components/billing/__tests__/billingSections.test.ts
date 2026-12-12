// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it } from "vitest"
import {
  BILLING_SECTION_GROUPS,
  BILLING_SECTIONS,
  billingSectionFor,
  billingSectionHref,
  isBillingRoute,
  oldBillingTabHref,
  showsBillingSection,
  type BillingSectionKey,
} from "../billingSections"
import {
  BILLING_CONTACT_SETTINGS_PATH,
  BILLING_PROFILE_SETTINGS_PATH,
  CREDENTIALING_SETTINGS_PATH,
  INSURANCE_PAYERS_SETTINGS_PATH,
  REFRESH_ELIGIBILITY_PATH,
} from "@/components/settings/paths"
import { findSettingsItem, movedSettingsHref } from "@/components/settings/registry"

const KEYS = Object.keys(BILLING_SECTIONS) as BillingSectionKey[]
const allOn = () => true

describe("the Billing menu's sections", () => {
  it("are each in exactly one group, in the order of the menu", () => {
    expect(BILLING_SECTION_GROUPS.map((group) => group.name)).toEqual([
      "Get paid",
      "Coverage",
      "Reports",
      "Setup",
    ])
    expect(BILLING_SECTION_GROUPS.flatMap((group) => group.sections).sort()).toEqual([...KEYS].sort())
  })

  it("map each route back to its own section", () => {
    for (const key of KEYS) {
      expect(billingSectionFor(billingSectionHref(key)), key).toBe(key)
    }
  })

  it.each([
    ["/dashboard/billing", "unbilled"],
    ["/dashboard/billing/", "unbilled"],
    ["/dashboard/billing/claims/c-1", "claims"],
    ["/dashboard/billing/setup", "setup"],
    ["/dashboard/billing/setup/payers", "payers"],
    ["/dashboard/billing/nowhere", null],
    ["/dashboard/billingx", null],
    ["/dashboard/patients/p1", null],
    [null, null],
  ])("open %s as %s", (pathname, key) => {
    expect(billingSectionFor(pathname)).toBe(key)
  })

  it("count Billing and everything under it as Billing, and nothing else", () => {
    expect(isBillingRoute("/dashboard/billing")).toBe(true)
    expect(isBillingRoute("/dashboard/billing/claims/c-1")).toBe(true)
    expect(isBillingRoute("/dashboard/billingx")).toBe(false)
    expect(isBillingRoute("/dashboard")).toBe(false)
    expect(isBillingRoute(null)).toBe(false)
  })
})

describe("who sees which section", () => {
  const visible = (showsClaims: boolean, isOn: (feature: string | undefined) => boolean = allOn) =>
    KEYS.filter((key) => showsBillingSection(key, showsClaims, isOn))

  it("a practice that files claims sees every section", () => {
    expect(visible(true)).toEqual(KEYS)
  })

  it("a practice that does not file claims sees only what is not about claims", () => {
    expect(visible(false)).toEqual(["unbilled", "balances", "reports", "setup", "identity"])
  })

  it("credentialing needs its feature as well as claims", () => {
    expect(visible(true, (feature) => feature !== "credentialing")).not.toContain("credentialing")
    expect(visible(true, (feature) => feature !== "credentialing")).toContain("payers")
  })
})

describe("old addresses", () => {
  it.each([
    ["unbilled", "/dashboard/billing/unbilled"],
    ["balances", "/dashboard/billing/balances"],
    ["claims", "/dashboard/billing/claims"],
    ["remittances", "/dashboard/billing/payments"],
    ["reports", "/dashboard/billing/reports"],
  ])("Billing's ?tab=%s lands on %s", (tab, href) => {
    expect(oldBillingTabHref(tab)).toBe(href)
  })

  it.each([null, "", "nonsense", "toString"])("Billing's ?tab=%s goes nowhere", (tab) => {
    expect(oldBillingTabHref(tab)).toBeNull()
  })

  it.each([
    ["billing-profile", "identity", BILLING_PROFILE_SETTINGS_PATH],
    ["billing-contact", "contact", BILLING_CONTACT_SETTINGS_PATH],
    ["insurance", "payers", INSURANCE_PAYERS_SETTINGS_PATH],
    ["refresh-eligibility", "eligibility", REFRESH_ELIGIBILITY_PATH],
    ["credentialing", "credentialing", CREDENTIALING_SETTINGS_PATH],
  ] as const)("Settings > %s moved to Billing's %s", (settingsId, key, path) => {
    expect(path).toBe(billingSectionHref(key))
    expect(findSettingsItem(settingsId)).toBeUndefined()
    expect(movedSettingsHref(settingsId, new URLSearchParams())).toBe(path)
    expect(movedSettingsHref(settingsId, new URLSearchParams("item=abc"))).toBe(`${path}?item=abc`)
  })

  it("Superbills stays in Settings", () => {
    expect(findSettingsItem("superbills")).toBeDefined()
    expect(movedSettingsHref("superbills", null)).toBeNull()
  })
})
