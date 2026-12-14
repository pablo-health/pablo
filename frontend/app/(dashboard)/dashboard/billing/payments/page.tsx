// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"

export default function PaymentsFromPayersPage() {
  return (
    <BillingPanel section="payments">
      <div data-testid="payments-empty" className="card py-12 text-center">
        <p className="text-sm font-medium text-neutral-900">No payments from payers yet</p>
        <p className="mt-1 text-sm text-neutral-500">
          Payments and denials from payers land here once a claim is adjudicated.
        </p>
      </div>
    </BillingPanel>
  )
}
