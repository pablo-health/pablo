// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { redirect } from "next/navigation"
import { BillingPanel } from "@/components/billing/BillingPanel"
import { useStaffBillingLanding } from "@/components/billing/useStaffBillingLanding"
import { BalancesView } from "@/components/billing/BalancesView"

export default function BalancesPage() {
  // A biller sees every client's amounts; other staff see none, so are sent on.
  const staffLanding = useStaffBillingLanding(true)
  if (staffLanding) redirect(staffLanding)
  if (staffLanding === undefined) return null
  return (
    <BillingPanel section="balances">
      <BalancesView />
    </BillingPanel>
  )
}
