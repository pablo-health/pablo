// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useFilesClaims } from "@/components/billing/billingSlots.extensions"
import { useFeature } from "@/lib/featureGates"
import { CREDENTIALING_FEATURE } from "./paths"

/**
 * Whether this practice is offered credentialing: the deployment offers it and
 * the practice files claims here. A contract is only worth applying for if you
 * bill the insurer, and an answer not known yet counts as no.
 */
export function useCredentialingOffered(): boolean {
  const offered = useFeature(CREDENTIALING_FEATURE)
  const filesClaims = useFilesClaims()
  return offered && filesClaims === true
}
