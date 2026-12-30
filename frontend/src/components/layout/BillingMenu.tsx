// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { usePathname } from "next/navigation"
import {
  BILLING_SECTION_GROUPS,
  BILLING_SECTIONS,
  billingSectionFor,
  billingSectionHref,
  showsBillingSection,
} from "@/components/billing/billingSections"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"
import { useFeaturePredicate } from "@/lib/featureGates"
import { sayPeople } from "@/lib/peopleTerm"
import { SectionMenu } from "./SectionMenu"
import { useIsStaff } from "./useIsStaff"

/** The sidebar on every Billing page: back to the main menu, and Billing's sections. */
export function BillingMenu() {
  const pathname = usePathname()
  // Claims items stay hidden until the answer is in, rather than flashing in and out.
  const showsClaims = useShowsClaimsWork() === true
  const isOn = useFeaturePredicate()
  const people = usePeopleTerm()
  // Home sends a staff member back to Billing, so their way out is Settings,
  // which shows the main menu.
  const isStaff = useIsStaff()
  const mainMenuHref = isStaff ? "/dashboard/settings" : "/dashboard"

  const groups = BILLING_SECTION_GROUPS.map((group) => ({
    name: group.name,
    items: group.sections
      .filter((key) => showsBillingSection(key, showsClaims, isOn))
      // Unbilled lists the caller's own visits; staff have none.
      .filter((key) => !(isStaff && key === "unbilled"))
      .map((key) => ({ key, label: sayPeople(BILLING_SECTIONS[key].label, people), href: billingSectionHref(key) })),
  })).filter((group) => group.items.length > 0)

  return (
    <SectionMenu
      label="Billing"
      testId="billing-menu"
      back={{ href: mainMenuHref, label: "Main menu" }}
      header={<p className="font-display text-xl font-semibold text-neutral-900">Billing</p>}
      groups={groups}
      open={billingSectionFor(pathname)}
    />
  )
}
