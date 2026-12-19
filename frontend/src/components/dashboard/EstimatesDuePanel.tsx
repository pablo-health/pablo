// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Good Faith Estimates still to issue, on the dashboard: how many, how many
 * are late, and each one linking to its client's Billing tab, Estimate part.
 * Renders nothing while loading, on an error, or when none is waiting.
 */

"use client"

import Link from "next/link"
import { AlertTriangle } from "lucide-react"

import { shortDate } from "@/components/payments/estimateDisplay"
import { useDraftEstimates } from "@/hooks/useGoodFaithEstimates"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import type { GoodFaithEstimate } from "@/types/goodFaithEstimates"

export function EstimatesDuePanel() {
  const { data } = useDraftEstimates()
  const drafts = data?.data ?? []
  if (drafts.length === 0) return null
  const overdue = drafts.filter((draft) => draft.overdue).length

  return (
    <section className="card" aria-labelledby="estimates-due-heading">
      <div className="flex items-center justify-between">
        <h2 id="estimates-due-heading" className="text-xl font-display font-semibold text-neutral-900">
          Estimates to issue
        </h2>
        <span className="text-sm text-neutral-500" data-testid="estimates-due-count">
          {drafts.length}
          {overdue > 0 && <span className="text-amber-800"> · {overdue} overdue</span>}
        </span>
      </div>
      <ul className="mt-3 space-y-1">
        {drafts.map((draft) => (
          <DraftRow key={draft.id} draft={draft} />
        ))}
      </ul>
    </section>
  )
}

function DraftRow({ draft }: { draft: GoodFaithEstimate }) {
  const people = usePeopleTerm()
  return (
    <li>
      <Link
        href={`/dashboard/patients/${draft.patient_id}?tab=estimate`}
        className="-mx-3 flex items-center justify-between rounded-md px-3 py-2 hover:bg-neutral-50"
      >
        <span className="truncate text-sm font-medium text-neutral-900">
          {draft.patient_name || `Unnamed ${people.one}`}
        </span>
        {draft.due_by &&
          (draft.overdue ? (
            <span className="flex shrink-0 items-center gap-1 text-xs font-medium text-amber-800">
              <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
              Overdue, was due {shortDate(draft.due_by)}
            </span>
          ) : (
            <span className="shrink-0 text-xs text-neutral-500">Due {shortDate(draft.due_by)}</span>
          ))}
      </Link>
    </li>
  )
}
