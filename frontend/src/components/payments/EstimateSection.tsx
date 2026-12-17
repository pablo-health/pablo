// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The Estimate part of a client's Billing tab: the Good Faith Estimate in
 * force, how much has been billed against it, the one action a pending draft
 * needs, and the earlier ones, collapsed.
 */

"use client"

import { useState } from "react"
import { Download } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { useCreateEstimate, usePatientEstimates } from "@/hooks/useGoodFaithEstimates"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { downloadEstimate } from "@/lib/api/goodFaithEstimates"
import { formatCents } from "@/lib/money"
import { saveFile } from "@/lib/saveFile"
import { cn } from "@/lib/utils"
import type { GoodFaithEstimate } from "@/types/goodFaithEstimates"
import { EstimateEditor } from "./EstimateEditor"
import {
  billedShare,
  currentEstimate,
  deliveryLine,
  dueLine,
  earlierEstimates,
  pendingDraft,
  periodLabel,
} from "./estimateDisplay"

function PdfButton({
  patientId,
  estimate,
  label,
}: {
  patientId: string
  estimate: GoodFaithEstimate
  label: string
}) {
  const [failed, setFailed] = useState(false)
  async function onClick() {
    setFailed(false)
    try {
      const file = await downloadEstimate(patientId, estimate.id)
      saveFile(file.blob, file.filename ?? "good-faith-estimate.pdf")
    } catch {
      setFailed(true)
    }
  }
  return (
    <span className="inline-flex items-center gap-2">
      <Button type="button" variant="outline" size="sm" onClick={() => void onClick()}>
        <Download className="mr-1 h-4 w-4" />
        {label}
      </Button>
      {failed && <span className="text-xs text-red-600">The PDF did not download.</span>}
    </span>
  )
}

function BilledSoFar({ estimate }: { estimate: GoodFaithEstimate }) {
  if (estimate.billed_cents === null || estimate.total_cents === null) return null
  const percent = Math.round(billedShare(estimate) * 100)
  const warn = estimate.over_by_300
  return (
    <div className="space-y-1" data-testid="estimate-billed">
      <p className={cn("text-sm", warn ? "font-medium text-amber-800" : "text-neutral-700")}>
        Billed so far: {formatCents(estimate.billed_cents)} of {formatCents(estimate.total_cents)}
      </p>
      <div
        role="progressbar"
        aria-label="Billed so far"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        data-warning={warn || undefined}
        className="h-2 w-full overflow-hidden rounded-full bg-neutral-100"
      >
        <div
          className={cn("h-full rounded-full", warn ? "bg-amber-500" : "bg-primary-500")}
          style={{ width: `${percent}%` }}
        />
      </div>
    </div>
  )
}

function CurrentEstimate({ patientId, estimate }: { patientId: string; estimate: GoodFaithEstimate }) {
  return (
    <div className="space-y-3 rounded-lg border border-neutral-200 p-4" data-testid="estimate-current">
      <div className="flex items-baseline justify-between gap-3">
        <p className="text-sm font-medium text-neutral-900">{periodLabel(estimate)}</p>
        <p className="text-sm font-semibold text-neutral-900">
          {estimate.total_cents === null ? "" : formatCents(estimate.total_cents)}
        </p>
      </div>
      <ul className="space-y-1 text-sm text-neutral-700">
        {estimate.line_items.map((line, index) => (
          <li key={index} className="flex justify-between gap-3">
            <span>
              {line.description}
              {line.service_code ? ` (${line.service_code})` : ""}
            </span>
            <span>
              {line.quantity} × {line.unit_cents === null ? "—" : formatCents(line.unit_cents)}
            </span>
          </li>
        ))}
      </ul>
      <BilledSoFar estimate={estimate} />
      <div className="flex items-center justify-between gap-3">
        <p className="text-xs text-neutral-500" data-testid="estimate-delivery">
          {deliveryLine(estimate)}
        </p>
        <PdfButton patientId={patientId} estimate={estimate} label="View PDF" />
      </div>
    </div>
  )
}

const STATUS_WORDS: Record<string, string> = { superseded: "Replaced", void: "Void" }

function EarlierEstimates({ patientId, estimates }: { patientId: string; estimates: GoodFaithEstimate[] }) {
  if (estimates.length === 0) return null
  return (
    <details className="text-sm" data-testid="estimate-earlier">
      <summary className="cursor-pointer text-neutral-700">Earlier estimates ({estimates.length})</summary>
      <ul className="mt-2 space-y-2">
        {estimates.map((estimate) => (
          <li key={estimate.id} className="flex items-center justify-between gap-3">
            <span className="text-neutral-700">
              {periodLabel(estimate)}
              {estimate.total_cents === null ? "" : ` · ${formatCents(estimate.total_cents)}`}
              {" · "}
              {[STATUS_WORDS[estimate.status], deliveryLine(estimate)].filter(Boolean).join(", ")}
            </span>
            {estimate.issued_at && (
              <PdfButton patientId={patientId} estimate={estimate} label="Download" />
            )}
          </li>
        ))}
      </ul>
    </details>
  )
}

export function EstimateSection({ patientId, selfPay }: { patientId: string; selfPay: boolean }) {
  const { data, isPending, error } = usePatientEstimates(patientId)
  const create = useCreateEstimate()
  const people = usePeopleTerm()
  const [editing, setEditing] = useState<GoodFaithEstimate | null>(null)

  if (isPending) return <Skeleton className="h-24 w-full" />
  if (error) return <p className="text-sm text-red-600">Estimates did not load.</p>

  const estimates = data?.data ?? []
  const current = currentEstimate(estimates)
  const draft = pendingDraft(estimates)
  const earlier = earlierEstimates(estimates, current)

  async function startDraft() {
    if (draft) return setEditing(draft)
    setEditing(await create.mutateAsync({ patientId }))
  }

  const action = (
    <Button
      type="button"
      size="sm"
      disabled={create.isPending}
      onClick={() => void startDraft().catch(() => undefined)}
    >
      {current ? "Draft new estimate" : "Draft estimate"}
    </Button>
  )

  return (
    <div className="space-y-4">
      {draft && (
        <div className="flex items-center justify-between gap-3" data-testid="estimate-due">
          <p className={cn("text-sm", draft.overdue ? "font-medium text-amber-800" : "text-neutral-700")}>
            {dueLine(draft, people.one)}
          </p>
          {action}
        </div>
      )}
      {current ? (
        <CurrentEstimate patientId={patientId} estimate={current} />
      ) : (
        !draft && (
          <div className="flex items-center justify-between gap-3" data-testid="estimate-empty">
            <p className="text-sm text-neutral-600">
              {selfPay ? `No estimate yet for this ${people.one}.` : "No estimate on file."}
            </p>
            {action}
          </div>
        )
      )}
      {create.error && (
        <p role="alert" className="text-sm text-red-600">
          {create.error instanceof Error && create.error.message
            ? create.error.message
            : "The draft did not start. Try again."}
        </p>
      )}
      <EarlierEstimates patientId={patientId} estimates={earlier} />
      {editing && (
        <EstimateEditor patientId={patientId} estimate={editing} onClose={() => setEditing(null)} />
      )}
    </div>
  )
}
