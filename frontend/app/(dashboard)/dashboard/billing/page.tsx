// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { BalancesView } from "@/components/billing/BalancesView"
import { BillerExport } from "@/components/billing/BillerExport"
import { BillingSetupGate } from "@/components/billing/BillingSetupGate"
import Link from "next/link"
import { useFilesClaims } from "@/components/billing/billingSlots.extensions"
import { ClaimsSetupChecklist } from "@/components/billing/ClaimsSetupChecklist"
import { CredentialingPrompt } from "@/components/billing/CredentialingPrompt"
import { ClaimsTracker } from "@/components/billing/claims/ClaimsTracker"
import { ClaimReminders } from "@/components/billing/claims/ClaimReminders"
import { RemittanceHolds } from "@/components/billing/claims/RemittanceHolds"
import { ReportsView } from "@/components/billing/ReportsView"
import { UnbilledQueue } from "@/components/billing/UnbilledQueue"
import { Button } from "@/components/ui/button"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"

export default function BillingPage() {
  const filesClaims = useFilesClaims() === true
  // The prompts above the tabs stay on filesClaims: holds and reminders show
  // only when a payer already wants an answer, whatever setup said.
  const showsClaims = useShowsClaimsWork() === true
  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-display font-semibold text-neutral-900">Billing</h1>
          <p className="text-sm text-neutral-600 mt-1">
            {showsClaims
              ? "Sessions that happened and haven’t been charged yet, and the claims filed for them."
              : filesClaims
                ? "Sessions that happened and haven’t been paid yet."
                : "Sessions that happened and haven’t been charged yet."}
          </p>
        </div>
        {/* Always here: the setup card goes away once setup is marked done,
            and its answers say they can be changed later. */}
        <Button asChild variant="outline" size="sm">
          <Link href="/dashboard/billing/setup">Billing setup</Link>
        </Button>
      </div>

      {/* The gate wraps the tabs rather than sitting above them: a build whose
          billing setup is a prerequisite renders that setup here in place of
          the queue, with the nav still around it, instead of sending the
          clinician to a settings page to come back later. */}
      <BillingSetupGate>
        {/* Above the tabs: noticing that a client stopped being billed
            should not depend on picking the right tab. Renders nothing when
            nothing is held, which is almost always. */}
        {filesClaims && <RemittanceHolds />}
        {/* What the payers have sent back that needs answering — a rejection,
            a denial, a filing deadline. These used to appear on the compliance
            dashboard beside a licence renewal; they are claims work and belong
            with it. Renders nothing when no claim needs anything. */}
        {filesClaims && <ClaimReminders />}
        {/* Every practice has setup to do, claims or not; card payments and
            rates are set up there too. Renders nothing once setup is done. */}
        <CredentialingPrompt />
        <Tabs defaultValue="unbilled">
          <TabsList>
            <TabsTrigger value="unbilled" data-testid="billing-tab-unbilled">
              Unbilled
            </TabsTrigger>
            <TabsTrigger value="balances" data-testid="billing-tab-balances">
              Balances
            </TabsTrigger>
            {showsClaims && (
              <>
                <TabsTrigger value="claims" data-testid="billing-tab-claims">
                  Claims
                </TabsTrigger>
                <TabsTrigger value="remittances" data-testid="billing-tab-remittances">
                  Remittances
                </TabsTrigger>
              </>
            )}
            <TabsTrigger value="reports" data-testid="billing-tab-reports">
              Reports
            </TabsTrigger>
          </TabsList>
          <TabsContent value="unbilled" className="space-y-6">
            <UnbilledQueue />
            {showsClaims && <BillerExport />}
          </TabsContent>
          <TabsContent value="balances">
            <BalancesView />
          </TabsContent>
          {showsClaims && (
            <>
              {/* The checklist is guidance, not a gate: it sits above the tracker
                  while setup is unfinished and never replaces it. */}
              <TabsContent value="claims" className="space-y-6">
                <ClaimsSetupChecklist />
                <ClaimsTracker />
              </TabsContent>
              <TabsContent value="remittances">
                <div className="card py-12 text-center">
                  <p className="text-sm font-medium text-neutral-900">No remittances yet</p>
                  <p className="mt-1 text-sm text-neutral-500">
                    Payments and denials from payers land here once a claim is adjudicated.
                  </p>
                </div>
              </TabsContent>
            </>
          )}
          <TabsContent value="reports">
            <ReportsView />
          </TabsContent>
        </Tabs>
      </BillingSetupGate>
    </div>
  )
}
