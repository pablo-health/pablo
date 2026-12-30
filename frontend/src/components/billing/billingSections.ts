// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The parts of Billing, in the groups the Billing menu shows them in. Each one
 * is a route under `/dashboard/billing`; the sidebar and the page both read the
 * open one from the path through `billingSectionFor`, so they always agree.
 */

import { CREDENTIALING_FEATURE } from "@/components/settings/paths"

export const BILLING_HREF = "/dashboard/billing"

export interface BillingSection {
  /** May hold `{people}`-style placeholders; render it through `sayPeople`. */
  label: string
  /** Path under `/dashboard/billing`; "" is Billing itself. */
  path: string
  /** One line under the panel's title. */
  desc?: string
  /** Only for a practice that files claims here (`useShowsClaimsWork`). */
  claimsOnly?: boolean
  /** Names an optional feature (see `useFeature`) the item needs. */
  feature?: string
}

export const BILLING_SECTIONS = {
  unbilled: { label: "Unbilled visits", path: "/unbilled" },
  claims: { label: "Claims", path: "/claims", claimsOnly: true },
  payments: { label: "Payments from payers", path: "/payments", claimsOnly: true },
  balances: { label: "{Person} balances", path: "/balances" },
  eligibility: {
    label: "Eligibility",
    path: "/eligibility",
    desc: "Check every active {person}'s plan at once and see who to contact.",
    claimsOnly: true,
  },
  reports: { label: "Reports", path: "/reports" },
  setup: { label: "Billing setup", path: "/setup" },
  payers: {
    label: "Insurance payers",
    path: "/setup/payers",
    desc: "Who you file claims with, and the filing deadlines each payer holds you to.",
    claimsOnly: true,
  },
  identity: {
    label: "Practice identity",
    path: "/setup/identity",
    desc: "Your practice's legal name and tax ID, for superbills and claims.",
  },
  contact: {
    label: "Billing contact",
    path: "/setup/contact",
    desc: "Where insurers and your clearinghouse reach you about enrollments and claims.",
    claimsOnly: true,
  },
  credentialing: {
    label: "Credentialing",
    path: "/setup/credentialing",
    desc: "Start with your NPI. We look up what the registry already knows, so an application asks you for less.",
    claimsOnly: true,
    feature: CREDENTIALING_FEATURE,
  },
} as const satisfies Record<string, BillingSection>

export type BillingSectionKey = keyof typeof BILLING_SECTIONS

/**
 * Sections that show only the signed-in member's own work: their signed visits,
 * or amounts for the clients they see. A staff member has neither, so each
 * would read as "nothing owed" without having looked. They are left out of a
 * staff member's menu, and their pages send one on (`useStaffBillingLanding`).
 */
export const OWN_WORK_SECTIONS: readonly BillingSectionKey[] = ["unbilled", "balances", "reports"]

export const BILLING_SECTION_GROUPS: { name: string; sections: BillingSectionKey[] }[] = [
  { name: "Get paid", sections: ["unbilled", "claims", "payments", "balances"] },
  { name: "Coverage", sections: ["eligibility"] },
  { name: "Reports", sections: ["reports"] },
  { name: "Setup", sections: ["setup", "payers", "identity", "contact", "credentialing"] },
]

export function billingSectionHref(key: BillingSectionKey): string {
  return `${BILLING_HREF}${BILLING_SECTIONS[key].path}`
}

export function isBillingRoute(pathname: string | null): boolean {
  return pathname === BILLING_HREF || !!pathname?.startsWith(`${BILLING_HREF}/`)
}

/**
 * The section a Billing path belongs to: Billing itself opens Unbilled visits,
 * and a claim's own page belongs to Claims. Null for any other path.
 */
export function billingSectionFor(pathname: string | null): BillingSectionKey | null {
  if (!pathname || !isBillingRoute(pathname)) return null
  const rest = pathname.slice(BILLING_HREF.length)
  if (rest === "" || rest === "/") return "unbilled"
  if (rest.startsWith("/claims/")) return "claims"
  const match = (Object.keys(BILLING_SECTIONS) as BillingSectionKey[]).find(
    (key) => BILLING_SECTIONS[key].path === rest,
  )
  return match ?? null
}

/** Whether the practice sees a section, given whether it files claims and which features are on. */
export function showsBillingSection(
  key: BillingSectionKey,
  showsClaims: boolean,
  isOn: (feature: string | undefined) => boolean,
): boolean {
  const section: BillingSection = BILLING_SECTIONS[key]
  return (!section.claimsOnly || showsClaims) && isOn(section.feature)
}

// Billing's tabs before it had a menu; "Remittances" became Payments from payers.
const OLD_TABS: Record<string, BillingSectionKey> = {
  unbilled: "unbilled",
  balances: "balances",
  claims: "claims",
  remittances: "payments",
  reports: "reports",
}

/** Where an old `/dashboard/billing?tab=` link now points, or null. */
export function oldBillingTabHref(tab: string | null): string | null {
  const key = tab && Object.hasOwn(OLD_TABS, tab) ? OLD_TABS[tab] : null
  return key ? billingSectionHref(key) : null
}
