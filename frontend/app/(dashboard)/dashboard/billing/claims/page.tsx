// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"
import { ClaimsSetupChecklist } from "@/components/billing/ClaimsSetupChecklist"
import { ClaimsTracker } from "@/components/billing/claims/ClaimsTracker"

export default function ClaimsPage() {
  return (
    <BillingPanel section="claims">
      {/* Guidance, not a gate: above the tracker while setup is unfinished. */}
      <ClaimsSetupChecklist />
      <ClaimsTracker />
    </BillingPanel>
  )
}
