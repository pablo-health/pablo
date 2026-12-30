// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useSettingsUserStatus } from "@/components/settings/useSettingsPreferences"

/**
 * Whether the signed-in member is staff, from `/me/status`. It shapes the nav
 * only and is never a security check: the server refuses staff on its own.
 */
export function useIsStaff(): boolean {
  return useSettingsUserStatus().data?.member_kind === "staff"
}

/**
 * Whether the signed-in member is staff and holds the biller role, so their
 * nav has Billing. Nav only, like `useIsStaff`.
 */
export function useIsStaffBiller(): boolean {
  const me = useSettingsUserStatus().data
  return me?.member_kind === "staff" && me.practice_roles?.includes("biller") === true
}
