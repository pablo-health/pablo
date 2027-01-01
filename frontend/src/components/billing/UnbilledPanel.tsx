// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { redirect } from "next/navigation"
import { BillerExport } from "./BillerExport"
import { BillingPanel } from "./BillingPanel"
import { useFilesClaims } from "./billingSlots.extensions"
import { CredentialingPrompt } from "./CredentialingPrompt"
import { ClaimReminders } from "./claims/ClaimReminders"
import { RemittanceHolds } from "./claims/RemittanceHolds"
import { UnbilledQueue } from "./UnbilledQueue"
import { useStaffBillingLanding } from "./useStaffBillingLanding"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"
import { useSessionWords } from "@/hooks/usePeopleTerm"

/**
 * Unbilled visits, which Billing opens on. The prompts that need an answer sit
 * at its top; each renders nothing when there is nothing to say. A staff
 * member is sent on (`useStaffBillingLanding`).
 */
export function UnbilledPanel() {
  const staffLanding = useStaffBillingLanding()
  const filesClaims = useFilesClaims() === true
  const visit = useSessionWords()
  // Holds and reminders stay on filesClaims: they show only when a payer
  // already wants an answer, whatever setup said.
  const showsClaims = useShowsClaimsWork() === true
  // Wait for who is asking, so a staff member never sees a queue that can't be theirs.
  if (staffLanding) redirect(staffLanding)
  if (staffLanding === undefined) return null
  return (
    <BillingPanel
      section="unbilled"
      desc={
        filesClaims
          ? `${visit.Many} that happened and haven’t been paid yet.`
          : `${visit.Many} that happened and haven’t been charged yet.`
      }
    >
      {filesClaims && <RemittanceHolds />}
      {filesClaims && <ClaimReminders />}
      <CredentialingPrompt />
      <UnbilledQueue />
      {showsClaims && <BillerExport />}
    </BillingPanel>
  )
}
