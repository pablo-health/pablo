// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"
import { BillingProfilePage } from "@/components/settings/pages/BillingProfilePage"

export default function PracticeIdentityPage() {
  return (
    <BillingPanel section="identity">
      <BillingProfilePage />
    </BillingPanel>
  )
}
