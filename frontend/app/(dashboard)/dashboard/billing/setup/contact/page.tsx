// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"
import { BillingContactPage as Contact } from "@/components/settings/pages/BillingContactPage"

export default function BillingContactPage() {
  return (
    <BillingPanel section="contact">
      <Contact />
    </BillingPanel>
  )
}
