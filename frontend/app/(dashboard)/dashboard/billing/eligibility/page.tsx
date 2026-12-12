// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"
import { RefreshEligibilityPage } from "@/components/settings/pages/RefreshEligibilityPage"

export default function EligibilityPage() {
  return (
    <BillingPanel section="eligibility">
      <RefreshEligibilityPage />
    </BillingPanel>
  )
}
