// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useSettingsUserStatus } from "@/components/settings/useSettingsPreferences"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"
import { billingSectionHref } from "./billingSections"

/**
 * Where a staff member is sent from a Billing page. A member without the biller
 * role goes to Settings. A biller stays on a page that shows every client
 * (`billerStays`: balances, reports); from one that shows only the member's own
 * work (`OWN_WORK_SECTIONS`) they go to Claims, or to balances when the practice
 * files no claims here. Null for a clinician, or a biller who stays; undefined
 * until the answers are in.
 */
export function useStaffBillingLanding(billerStays = false): string | null | undefined {
  const status = useSettingsUserStatus()
  const showsClaims = useShowsClaimsWork()
  const me = status.data
  if (me === undefined) return status.isError ? null : undefined
  if (me.member_kind !== "staff") return null
  if (me.practice_roles?.includes("biller") !== true) return "/dashboard/settings"
  if (billerStays) return null
  if (showsClaims === undefined) return undefined
  return billingSectionHref(showsClaims ? "claims" : "balances")
}
