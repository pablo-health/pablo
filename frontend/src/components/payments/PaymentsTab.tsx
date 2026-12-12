// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * PaymentsTab
 *
 * The Payments section of the chart's Billing tab, for self-pay: the card on
 * file, and what has been charged to it. Charging itself lives on the signed
 * note, where the clinician already knows the session happened — this section
 * is where the card is set up and the ledger is read.
 */

"use client"

import { CardOnFileSection } from "./CardOnFileSection"
import { ChargeHistory } from "./ChargeHistory"
import { RecordPaymentAction } from "./RecordPaymentDialog"

interface PaymentsTabProps {
  patientId: string
  /**
   * False for a role that does not show the client's amounts: the card, and
   * Record payment with no balance (Balance, which holds it otherwise, is hidden).
   */
  showsCharges?: boolean
}

export function PaymentsTab({ patientId, showsCharges = true }: PaymentsTabProps) {
  return (
    <div className="space-y-6">
      <section>
        <h4 className="mb-3 text-sm font-semibold text-neutral-900">Card on file</h4>
        <CardOnFileSection patientId={patientId} />
      </section>
      {showsCharges ? (
        <section>
          <h4 className="mb-3 text-sm font-semibold text-neutral-900">Charges</h4>
          <ChargeHistory patientId={patientId} />
        </section>
      ) : (
        <RecordPaymentAction patientId={patientId} balanceCents={null} />
      )}
    </div>
  )
}
