// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { ReactNode } from "react"
import { notFound } from "next/navigation"
import { BillingSetupGate } from "@/components/billing/BillingSetupGate"
import { BILLING_SECTIONS, type BillingSection, type BillingSectionKey } from "./billingSections"
import { SettingsSavedProvider } from "@/components/settings/SettingsSavedContext"
import { SavedIndicator, useSavedFlash } from "@/components/settings/ui"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"
import { useSettledFeature } from "@/lib/featureGates"
import { sayPeople } from "@/lib/peopleTerm"

// The panels that were Billing's tabs: a deployment's setup gate may stand in for them.
const BEHIND_SETUP_GATE: BillingSectionKey[] = ["unbilled", "claims", "payments", "balances", "reports"]

interface BillingPanelProps {
  section: BillingSectionKey
  /** Replaces the section's own line under the title. */
  desc?: string
  children: ReactNode
}

/**
 * One Billing menu item's page: its title, then its content. The route enforces
 * the item's gate itself, so a hidden item's address is a 404, not just unlinked.
 */
export function BillingPanel({ section, desc, children }: BillingPanelProps) {
  const item: BillingSection = BILLING_SECTIONS[section]
  const showsClaims = useShowsClaimsWork()
  const enabled = useSettledFeature(item.feature)
  const people = usePeopleTerm()
  // Setup pages save on change; the settings shell's "Saved" flash comes with them.
  const { saved, flashSaved } = useSavedFlash()

  if (enabled === false || (item.claimsOnly && showsClaims === false)) notFound()
  if (enabled === null || (item.claimsOnly && showsClaims === undefined)) return null

  const line = desc ?? item.desc
  const body = BEHIND_SETUP_GATE.includes(section) ? (
    <BillingSetupGate>{children}</BillingSetupGate>
  ) : (
    children
  )

  return (
    <SettingsSavedProvider saved={saved} flashSaved={flashSaved}>
      <div className="space-y-6">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h1 className="text-3xl font-display font-semibold text-neutral-900">{sayPeople(item.label, people)}</h1>
            {line && <p className="mt-1 text-sm text-neutral-600">{sayPeople(line, people)}</p>}
          </div>
          <SavedIndicator saved={saved} />
        </div>
        {body}
      </div>
    </SettingsSavedProvider>
  )
}
