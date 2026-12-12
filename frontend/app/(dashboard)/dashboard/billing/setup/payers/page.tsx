// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"
import { InsurancePage } from "@/components/settings/pages/InsurancePage"

export default function InsurancePayersPage() {
  return (
    <BillingPanel section="payers">
      <InsurancePage />
    </BillingPanel>
  )
}
