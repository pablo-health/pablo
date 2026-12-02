// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * Render slots for content that differs *inside* a shared Billing page.
 *
 * Same idiom as `settingsSlots.extensions.tsx`: a downstream build replaces
 * THIS FILE ONLY. A slot that adds content is a component rendered as
 * `<Slot />`, so it may use hooks and fetch its own data without inheriting the
 * caller's hook order; the base build renders nothing from it. A slot whose
 * answer several places must agree on (a tab inside `TabsList`, each queue
 * row) is a hook the callers read, and its base answer keeps this build as is.
 *
 * This is not `BillingSetupGate`. The gate answers "is the queue usable yet"
 * for a hard prerequisite; these slots add content beside work that is already
 * usable.
 */

import type { ReactNode } from "react"

/**
 * Extra rows at the end of the claims setup checklist, rendered inside its
 * list — so a deployment can add a step of its own (payer enrollment, say)
 * without forking the card. A row renders its own `<li>`.
 *
 * The card's visibility follows the core steps only: it disappears once those
 * are done, taking any extra rows with it. A step that has to outlive core
 * setup belongs in `BillingSetupGate`, which owns the whole tab, not here.
 */
export function ClaimsSetupSteps(): ReactNode {
  return null
}

/**
 * Whether this practice files insurance claims here. The base build says yes.
 *
 * A deployment may answer per practice. `false` leaves Billing to card
 * payments, balances and reports: no Claims or Remittances tab, no claim
 * prompts above the tabs, no claim sections in Reports, and no claim actions
 * in the unbilled queue. Answer `undefined` while the answer is loading or
 * failed to load: the page hides claims work, and a queue row offers no charge
 * at all, since "Charge card" alone would bill a covered client the full rate.
 */
export function useFilesClaims(): boolean | undefined {
  return true
}
