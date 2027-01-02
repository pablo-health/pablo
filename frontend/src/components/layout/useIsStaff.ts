// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BILLING_HREF, billingSectionHref } from "@/components/billing/billingSections"
import { useSettingsUserStatus } from "@/components/settings/useSettingsPreferences"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"
import { staffNavItems, type NavItem } from "./sidebarExtensions"

/**
 * Whether the signed-in member is staff, from `/me/status`. It shapes the nav
 * only and is never a security check: the server refuses staff on its own.
 */
export function useIsStaff(): boolean {
  return useSettingsUserStatus().data?.member_kind === "staff"
}

/**
 * Like `useIsStaff`, but undefined until `/me/status` answers, for a link whose
 * address differs by member kind. If status cannot load, the member is taken as
 * a clinician, the way `useIsStaff` takes them. Nav only.
 */
export function useIsStaffOnceKnown(): boolean | undefined {
  const status = useSettingsUserStatus()
  if (status.data) return status.data.member_kind === "staff"
  return status.isError ? false : undefined
}

/**
 * The items the signed-in member's roles would give them as staff, Billing
 * opening on Claims, or on balances when the practice files no claims here.
 * Undefined while an answer they depend on loads. Nav only, like `useIsStaff`.
 */
export function useStaffNavItems(): NavItem[] | undefined {
  const me = useSettingsUserStatus().data
  const showsClaims = useShowsClaimsWork()
  if (!me) return undefined
  const items = staffNavItems(me.practice_roles)
  if (!items.some((item) => item.href === BILLING_HREF)) return items
  if (showsClaims === undefined) return undefined
  const billing = billingSectionHref(showsClaims ? "claims" : "balances")
  return items.map((item) => (item.href === BILLING_HREF ? { ...item, href: billing } : item))
}
