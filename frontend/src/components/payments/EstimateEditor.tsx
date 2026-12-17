// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The draft editor for a Good Faith Estimate: the services, how many, the
 * fee, the dates it covers and any diagnosis codes, then Issue. Changes are
 * saved as part of Issue. Void is in the More menu, away from Issue.
 */

"use client"

import { useState } from "react"
import Link from "next/link"
import { MoreHorizontal, Plus, Trash2 } from "lucide-react"
import { BILLING_PROFILE_SETTINGS_PATH } from "@/components/settings/paths"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useIssueEstimate, useUpdateEstimate, useVoidEstimate } from "@/hooks/useGoodFaithEstimates"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { usePortalSettings } from "@/hooks/usePortalSettings"
import { ApiError } from "@/lib/api/client"
import { useFeature } from "@/lib/featureGates"
import { centsToDollars, dollarsToCents, formatCents } from "@/lib/money"
import type { EstimateDraftChange, GoodFaithEstimate } from "@/types/goodFaithEstimates"
import { missingDetailsLine } from "./estimateDisplay"

interface LineForm {
  description: string
  service_code: string
  rate: string
  quantity: string
}

interface DraftForm {
  period_start: string
  period_end: string
  lines: LineForm[]
  diagnosis: string
}

function formFrom(estimate: GoodFaithEstimate): DraftForm {
  return {
    period_start: estimate.period_start,
    period_end: estimate.period_end,
    lines: estimate.line_items.map((line) => ({
      description: line.description,
      service_code: line.service_code ?? "",
      rate: line.unit_cents === null ? "" : centsToDollars(line.unit_cents),
      quantity: String(line.quantity),
    })),
    diagnosis: estimate.diagnosis_codes.join(", "),
  }
}

function changeFrom(form: DraftForm): EstimateDraftChange {
  return {
    period_start: form.period_start,
    period_end: form.period_end,
    line_items: form.lines.map((line) => ({
      description: line.description.trim(),
      service_code: line.service_code.trim() || null,
      unit_cents: dollarsToCents(line.rate),
      quantity: Math.max(1, Number.parseInt(line.quantity, 10) || 1),
    })),
    diagnosis_codes: form.diagnosis
      .split(",")
      .map((code) => code.trim())
      .filter(Boolean),
  }
}

function totalOf(change: EstimateDraftChange): number | null {
  const lines = change.line_items ?? []
  if (lines.some((line) => line.unit_cents === null)) return null
  return lines.reduce((sum, line) => sum + (line.unit_cents ?? 0) * line.quantity, 0)
}

function errorText(error: unknown): string | null {
  if (!error) return null
  return error instanceof Error && error.message ? error.message : "That did not save. Try again."
}

/** The practice details a refused Issue named, as one line; null for any other failure. */
function missingDetails(error: unknown): string | null {
  return error instanceof ApiError ? missingDetailsLine(error.details?.missing) : null
}

interface EstimateEditorProps {
  patientId: string
  estimate: GoodFaithEstimate
  onClose: () => void
}

export function EstimateEditor({ patientId, estimate, onClose }: EstimateEditorProps) {
  const [form, setForm] = useState<DraftForm>(() => formFrom(estimate))
  const [menuOpen, setMenuOpen] = useState(false)
  const update = useUpdateEstimate()
  const issue = useIssueEstimate()
  const voidDraft = useVoidEstimate()
  const people = usePeopleTerm()
  // The server sends to the portal only when the deployment serves one and the practice offers it.
  const deploymentPortal = useFeature("patient_portal")
  const { data: portal } = usePortalSettings({ enabled: deploymentPortal })
  const toPortal = deploymentPortal && portal?.enabled === true

  const change = changeFrom(form)
  const total = totalOf(change)
  const edited = JSON.stringify(change) !== JSON.stringify(changeFrom(formFrom(estimate)))
  const busy = update.isPending || issue.isPending || voidDraft.isPending
  const failure = update.error ?? issue.error ?? voidDraft.error
  const missing = missingDetails(failure)
  const error = missing ?? errorText(failure)

  const setLine = (index: number, patch: Partial<LineForm>) =>
    setForm((current) => ({
      ...current,
      lines: current.lines.map((line, i) => (i === index ? { ...line, ...patch } : line)),
    }))

  async function onIssue() {
    const ids = { patientId, estimateId: estimate.id }
    if (edited) await update.mutateAsync({ ...ids, change })
    await issue.mutateAsync(ids)
    onClose()
  }

  async function onVoid() {
    setMenuOpen(false)
    await voidDraft.mutateAsync({ patientId, estimateId: estimate.id })
    onClose()
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Good Faith Estimate</DialogTitle>
          <DialogDescription>
            {toPortal
              ? `Issue sends it to the ${people.one}’s portal.`
              : `Issue downloads a PDF to give the ${people.one}.`}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Label htmlFor="estimate-start">From</Label>
              <Input
                id="estimate-start"
                type="date"
                value={form.period_start}
                onChange={(e) => setForm({ ...form, period_start: e.target.value })}
              />
            </div>
            <div>
              <Label htmlFor="estimate-end">To</Label>
              <Input
                id="estimate-end"
                type="date"
                value={form.period_end}
                onChange={(e) => setForm({ ...form, period_end: e.target.value })}
              />
            </div>
          </div>

          <fieldset className="space-y-2">
            <legend className="text-sm font-medium text-neutral-900">Services</legend>
            {form.lines.map((line, index) => (
              <div
                key={index}
                className="grid grid-cols-[1fr_6rem_6rem_4rem_auto] items-end gap-2"
                data-testid="estimate-line"
              >
                <div>
                  <Label htmlFor={`estimate-line-${index}-description`}>Service</Label>
                  <Input
                    id={`estimate-line-${index}-description`}
                    value={line.description}
                    onChange={(e) => setLine(index, { description: e.target.value })}
                  />
                </div>
                <div>
                  <Label htmlFor={`estimate-line-${index}-code`}>Code</Label>
                  <Input
                    id={`estimate-line-${index}-code`}
                    value={line.service_code}
                    onChange={(e) => setLine(index, { service_code: e.target.value })}
                  />
                </div>
                <div>
                  <Label htmlFor={`estimate-line-${index}-rate`}>Fee</Label>
                  <Input
                    id={`estimate-line-${index}-rate`}
                    inputMode="decimal"
                    value={line.rate}
                    onChange={(e) => setLine(index, { rate: e.target.value })}
                  />
                </div>
                <div>
                  <Label htmlFor={`estimate-line-${index}-quantity`}>Count</Label>
                  <Input
                    id={`estimate-line-${index}-quantity`}
                    inputMode="numeric"
                    value={line.quantity}
                    onChange={(e) => setLine(index, { quantity: e.target.value })}
                  />
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  aria-label={`Remove ${line.description || "service"}`}
                  disabled={form.lines.length === 1}
                  onClick={() =>
                    setForm({ ...form, lines: form.lines.filter((_, i) => i !== index) })
                  }
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              </div>
            ))}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() =>
                setForm({
                  ...form,
                  lines: [...form.lines, { description: "", service_code: "", rate: "", quantity: "1" }],
                })
              }
            >
              <Plus className="mr-1 h-4 w-4" />
              Add a service
            </Button>
          </fieldset>

          <div>
            <Label htmlFor="estimate-diagnosis">Diagnosis codes (optional)</Label>
            <Input
              id="estimate-diagnosis"
              placeholder="F41.1"
              value={form.diagnosis}
              onChange={(e) => setForm({ ...form, diagnosis: e.target.value })}
            />
          </div>

          <p className="text-sm font-medium text-neutral-900" data-testid="estimate-editor-total">
            Total: {total === null ? "add a fee to each service" : formatCents(total)}
          </p>
          {error && (
            <p role="alert" className="text-sm text-red-600">
              {error}
              {missing && (
                <>
                  {" "}
                  <Link href={BILLING_PROFILE_SETTINGS_PATH} className="underline">
                    Open billing settings
                  </Link>
                </>
              )}
            </p>
          )}
        </div>

        <DialogFooter className="items-center sm:justify-between">
          <div className="relative">
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label="More"
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen((open) => !open)}
            >
              <MoreHorizontal className="h-4 w-4" />
            </Button>
            {menuOpen && (
              <div className="absolute bottom-full left-0 mb-1 rounded-md border border-neutral-200 bg-white p-1 shadow-md">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={busy}
                  onClick={() => void onVoid().catch(() => undefined)}
                >
                  Void this draft
                </Button>
              </div>
            )}
          </div>
          <div className="flex gap-2">
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
              Cancel
            </Button>
            <Button
              type="button"
              disabled={busy || total === null || form.lines.length === 0}
              onClick={() => void onIssue().catch(() => undefined)}
            >
              {issue.isPending ? "Issuing…" : "Issue"}
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
