// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useSettingsUserStatus } from "@/components/settings/useSettingsPreferences"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"
import { billingSectionHref } from "./billingSections"

/**
 * Where a section that shows only the member's own work (`OWN_WORK_SECTIONS`)
 * sends a staff member. Unbilled lists the caller's own signed visits, and
 * balances and reports the amounts for clients they see; staff have neither. So
 * a biller goes to Claims, or to Settings when the practice files no claims
 * here. Null for a clinician; undefined until the answers are in.
 */
export function useStaffBillingLanding(): string | null | undefined {
  const status = useSettingsUserStatus()
  const showsClaims = useShowsClaimsWork()
  const me = status.data
  if (me === undefined) return status.isError ? null : undefined
  if (me.member_kind !== "staff") return null
  if (me.practice_roles?.includes("biller") !== true) return "/dashboard/settings"
  if (showsClaims === undefined) return undefined
  return showsClaims ? billingSectionHref("claims") : "/dashboard/settings"
}
