// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { redirect, useSearchParams } from "next/navigation"
import { oldBillingTabHref } from "@/components/billing/billingSections"
import { UnbilledPanel } from "@/components/billing/UnbilledPanel"

export default function BillingPage() {
  // Billing had tabs before it had a menu; an old `?tab=` link lands on its item.
  const moved = oldBillingTabHref(useSearchParams().get("tab"))
  if (moved) redirect(moved)
  return <UnbilledPanel />
}
