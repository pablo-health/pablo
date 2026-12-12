// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"
import { BalancesView } from "@/components/billing/BalancesView"

export default function BalancesPage() {
  return (
    <BillingPanel section="balances">
      <BalancesView />
    </BillingPanel>
  )
}
