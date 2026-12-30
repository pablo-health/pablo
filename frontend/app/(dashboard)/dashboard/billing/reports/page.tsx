// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { redirect } from "next/navigation"
import { BillingPanel } from "@/components/billing/BillingPanel"
import { useStaffBillingLanding } from "@/components/billing/useStaffBillingLanding"
import { ReportsView } from "@/components/billing/ReportsView"

export default function ReportsPage() {
  // A staff member sees amounts for no client, so they are sent on before anything shows.
  const staffLanding = useStaffBillingLanding()
  if (staffLanding) redirect(staffLanding)
  if (staffLanding === undefined) return null
  return (
    <BillingPanel section="reports">
      <ReportsView />
    </BillingPanel>
  )
}
