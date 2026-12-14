// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"
import { ReportsView } from "@/components/billing/ReportsView"

export default function ReportsPage() {
  return (
    <BillingPanel section="reports">
      <ReportsView />
    </BillingPanel>
  )
}
