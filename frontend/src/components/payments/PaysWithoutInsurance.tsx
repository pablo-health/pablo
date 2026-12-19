// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Whether a client pays without insurance, beside their coverage on the
 * Billing tab. The client answers it on an intake form; the clinician can
 * change it here. A self-pay client is the one who gets a Good Faith Estimate.
 */

"use client"

import { useState } from "react"
import { useQueries } from "@tanstack/react-query"
import { AlertCircle } from "lucide-react"

import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import { useIntakeAssignments } from "@/hooks/useIntakeArtifacts"
import { intakeReviewKeys } from "@/hooks/useIntakeReview"
import { allows, usePatient, useUpdatePatient } from "@/hooks/usePatients"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { getIntakeReview, type IntakeAssignment, type IntakeReview } from "@/lib/api/intakeReview"
import { shortDate } from "./estimateDisplay"

const HANDED_IN = new Set(["submitted", "needs_correction", "accepted"])

interface IntakeAnswer {
  selfPay: boolean
  answeredOn: string
}

/** The answer on the newest handed-in form that asked; reads forms only once the flag is set. */
function useIntakePaymentAnswer(patientId: string, answered: boolean): IntakeAnswer | null {
  const assignments = useIntakeAssignments(answered ? patientId : undefined)
  const handedIn = (assignments.data ?? [])
    .filter((a): a is IntakeAssignment & { submitted_at: string } =>
      HANDED_IN.has(a.status) && a.submitted_at !== null,
    )
    .sort((a, b) => b.submitted_at.localeCompare(a.submitted_at))
  const reviews = useQueries({
    queries: handedIn.map((assignment) => ({
      queryKey: intakeReviewKeys.detail(patientId, assignment.id),
      queryFn: () => getIntakeReview(patientId, assignment.id),
      retry: false,
    })),
  })
  for (const [index, review] of reviews.entries()) {
    const key = paymentKey(review.data)
    if (key) return { selfPay: key === "self_pay", answeredOn: handedIn[index].submitted_at }
  }
  return null
}

function paymentKey(review: IntakeReview | undefined): string | null {
  const item = review?.items.find((i) => i.item_type === "payment_method")
  const key = item?.value?.key
  return key === "self_pay" || key === "insurance" ? key : null
}

export function PaysWithoutInsurance({ patientId }: { patientId: string }) {
  const people = usePeopleTerm()
  const { data: patient } = usePatient(patientId)
  const update = useUpdatePatient()
  const [problem, setProblem] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const value = patient?.pays_without_insurance ?? null
  const intake = useIntakePaymentAnswer(patientId, value !== null)
  if (!patient) return null

  async function save(next: boolean) {
    setSaved(false)
    setProblem(null)
    try {
      await update.mutateAsync({ patientId, data: { pays_without_insurance: next } })
      setSaved(true)
    } catch {
      setProblem("That could not be saved. Try again.")
    }
  }

  let source: string | null = null
  if (intake) {
    const on = shortDate(intake.answeredOn)
    source =
      intake.selfPay === value
        ? `From the intake form, ${on}.`
        : `On the intake form, ${on}, the ${people.one} chose ${intake.selfPay ? "to pay without insurance" : "insurance"}.`
  }

  return (
    <div className="mb-4 space-y-1">
      <div className="flex items-center gap-2">
        <Checkbox
          id="pays-without-insurance"
          checked={value === true}
          disabled={!allows(patient, "edit_rates") || update.isPending}
          onCheckedChange={(checked) => void save(checked === true)}
        />
        <Label htmlFor="pays-without-insurance">Pays without insurance</Label>
        {saved && (
          <span role="status" className="text-sm text-neutral-600">
            Saved
          </span>
        )}
      </div>
      {source && <p className="text-xs text-neutral-500">{source}</p>}
      {problem && (
        <p role="alert" className="flex items-start gap-2 text-sm text-red-600">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          {problem}
        </p>
      )}
    </div>
  )
}
