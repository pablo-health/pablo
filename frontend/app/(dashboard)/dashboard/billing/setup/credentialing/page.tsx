// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BillingPanel } from "@/components/billing/BillingPanel"
import { CredentialingStartPage } from "@/components/settings/pages/CredentialingStartPage"

export default function CredentialingPage() {
  return (
    <BillingPanel section="credentialing">
      <CredentialingStartPage />
    </BillingPanel>
  )
}
