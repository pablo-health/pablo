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
