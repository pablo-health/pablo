// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useFilesClaims } from "@/components/billing/billingSlots.extensions"
import { usePreferences } from "@/hooks/usePreferences"

/**
 * Whether to show claims work (claims pages, payer reports, chart insurance):
 * the practice files claims here and did not tell Get Paid setup it takes
 * self-pay clients only. Asking for credentialing outranks a self-pay-only
 * answer. Undefined until both answers are in. Get Paid must not use it: it
 * keeps offering own-insurance billing so the answer can change.
 */
export function useShowsClaimsWork(): boolean | undefined {
  const filesClaims = useFilesClaims()
  const { data: preferences } = usePreferences()
  if (filesClaims === false) return false
  if (filesClaims === undefined || preferences === undefined) return undefined
  if (preferences.billing_setup_wants_credentialing === true) return true
  const state = preferences.billing_setup_state
  return !(state?.length === 1 && state[0] === "self_pay")
}
