// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Good Faith Estimates in the client portal: each one the practice issued,
 * to download; "I received this estimate" on one sent here and not yet
 * confirmed; and a way to ask for a new one.
 *
 * The section shows only once the client has an estimate (`EstimatesGate`).
 */

"use client"

import { useState, type ReactNode } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { periodLabel, shortDate } from "@/components/payments/estimateDisplay"
import {
  acknowledgeMyEstimate,
  downloadMyEstimate,
  listMyEstimates,
  requestNewEstimate,
} from "@/lib/api/patientEstimates"
import { formatCents } from "@/lib/money"
import { saveFile } from "@/lib/saveFile"
import type { GoodFaithEstimate } from "@/types/goodFaithEstimates"

export const estimatesKey = (token: string) => ["patient-estimates", token] as const

function useMyEstimates(sessionToken: string) {
  return useQuery({
    queryKey: estimatesKey(sessionToken),
    queryFn: () => listMyEstimates(sessionToken),
  })
}

const newestFirst = (a: GoodFaithEstimate, b: GoodFaithEstimate) =>
  (b.issued_at ?? b.created_at).localeCompare(a.issued_at ?? a.created_at)

function EstimateRow({ sessionToken, estimate }: { sessionToken: string; estimate: GoodFaithEstimate }) {
  const queryClient = useQueryClient()
  const [downloadFailed, setDownloadFailed] = useState(false)
  const acknowledge = useMutation({
    mutationFn: () => acknowledgeMyEstimate(sessionToken, estimate.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: estimatesKey(sessionToken) }),
  })

  async function download() {
    setDownloadFailed(false)
    try {
      const file = await downloadMyEstimate(sessionToken, estimate.id)
      saveFile(file.blob, file.filename ?? "good-faith-estimate.pdf")
    } catch {
      setDownloadFailed(true)
    }
  }

  const awaitingReceipt = estimate.delivered_via === "portal" && !estimate.acknowledged_at
  return (
    <li className="space-y-2 rounded-lg border border-neutral-200 p-4" data-testid="portal-estimate">
      <div className="flex items-baseline justify-between gap-3">
        <p className="font-medium text-neutral-900">{periodLabel(estimate)}</p>
        {estimate.total_cents !== null && (
          <p className="font-semibold text-neutral-900">{formatCents(estimate.total_cents)}</p>
        )}
      </div>
      {estimate.issued_at && (
        <p className="text-sm text-neutral-600">
          Issued {shortDate(estimate.issued_at)}
          {estimate.acknowledged_at ? ` · received ${shortDate(estimate.acknowledged_at)}` : ""}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" variant="outline" size="sm" onClick={() => void download()}>
          Download
        </Button>
        {awaitingReceipt && (
          <Button
            type="button"
            size="sm"
            disabled={acknowledge.isPending}
            onClick={() => acknowledge.mutate()}
          >
            I received this estimate
          </Button>
        )}
      </div>
      {downloadFailed && <p className="text-sm text-red-600">The PDF did not download. Try again.</p>}
      {acknowledge.isError && <p className="text-sm text-red-600">That did not go through. Try again.</p>}
    </li>
  )
}

export function PortalEstimates({ sessionToken }: { sessionToken: string }) {
  const estimates = useMyEstimates(sessionToken)
  const request = useMutation({ mutationFn: () => requestNewEstimate(sessionToken) })

  if (estimates.isPending) return <p className="text-sm text-neutral-600">Loading…</p>
  if (estimates.isError) {
    return <p className="text-sm text-neutral-600">Your estimates did not load. Try again later.</p>
  }

  return (
    <div className="flex flex-col gap-6" data-testid="portal-estimates">
      <ul className="space-y-3">
        {[...estimates.data.data].sort(newestFirst).map((estimate) => (
          <EstimateRow key={estimate.id} sessionToken={sessionToken} estimate={estimate} />
        ))}
      </ul>
      <div>
        {request.isSuccess ? (
          <p className="text-sm text-neutral-700" data-testid="portal-estimates-requested">
            New estimate requested.
          </p>
        ) : (
          <Button
            type="button"
            variant="link"
            className="px-0"
            disabled={request.isPending}
            onClick={() => request.mutate()}
          >
            Request a new estimate
          </Button>
        )}
        {request.isError && <p className="text-sm text-red-600">That did not go through. Try again.</p>}
      </div>
    </div>
  )
}

/** Shows the section once the client has an estimate; nothing while it loads. */
export function EstimatesGate({ sessionToken, children }: { sessionToken: string; children: ReactNode }) {
  const estimates = useMyEstimates(sessionToken)
  return estimates.data && estimates.data.data.length > 0 ? <>{children}</> : null
}

/** The tile's line on the portal home screen. */
export function EstimatesSummary({ sessionToken }: { sessionToken: string }) {
  const estimates = useMyEstimates(sessionToken)
  if (!estimates.data) return null
  const waiting = estimates.data.data.filter(
    (e) => e.delivered_via === "portal" && !e.acknowledged_at,
  ).length
  return <>{waiting > 0 ? "A new estimate to look at" : "Your estimates"}</>
}
