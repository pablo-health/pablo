// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The review step between "File claim" and a queued claim.
 *
 * Opening the dialog builds a draft from the visit (or picks up the draft
 * already on it), shows what the scrub finds, and offers "Review and file".
 * Filing runs the scrub for real: a clean claim becomes `validated` and
 * reads "Queued to send"; a blocking finding comes back as a refusal, is
 * listed here, and the button stays disabled until the visit or the
 * coverage is fixed and the claim rebuilt. A blocking finding about the
 * visit's codes opens the visit-codes editor here; saving it rebuilds the
 * claim. Nothing here sends anything —
 * a validated claim is picked up by the outbox.
 *
 * The body is mounted only while the dialog is open, so every open starts
 * from a clean state without an effect having to reset anything.
 */

"use client"

import { useEffect, useState } from "react"
import Link from "next/link"
import { useBuildClaim, useClaim, useValidateClaim } from "@/hooks/useClaims"
import { useAppointment } from "@/hooks/useAppointments"
import { usePatientCoverage } from "@/hooks/useCoverage"
import { blockingFindingsFrom } from "@/lib/api/claims"
import { formatCents } from "@/lib/money"
import { BILLING_PROFILE_SETTINGS_PATH } from "@/components/settings/paths"
import type { ClaimFinding } from "@/types/claims"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Skeleton } from "@/components/ui/skeleton"
import { VisitCodesSection } from "../VisitCodesEditor"
import { ClaimStateBadge } from "./ClaimBadges"
import { ClaimFindings } from "./ClaimFindings"
import { formatIsoDate } from "./claimPresentation"
import { useSessionWords } from "@/hooks/usePeopleTerm"

interface ClaimReviewDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The visit to build a claim from; ignored when `claimId` is given. */
  appointmentId: string
  patientName: string
  /** A draft already on the visit, to review instead of building another. */
  claimId?: string
}

export function ClaimReviewDialog({ open, onOpenChange, ...body }: ClaimReviewDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>File a claim for {body.patientName}</DialogTitle>
          <DialogDescription>
            The claim is built from the visit, the coverage on file and the practice&rsquo;s
            billing identity. Filing checks it and queues it to send.
          </DialogDescription>
        </DialogHeader>
        {open && <ReviewBody {...body} onClose={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  )
}

/**
 * A finding about who is filing — the practice's billing identity or the
 * clinician's own identifiers — is fixed on the practice profile page, not
 * on the visit or the coverage.
 */
function namesProfileField(finding: ClaimFinding): boolean {
  const field = finding.field ?? ""
  return field.startsWith("billing_provider.") || field.startsWith("rendering_provider.")
}

const VISIT_CODE_FIELD = /^(diagnosis_codes(\[\d+\])?|lines\[\d+\]\.(cpt|units|modifiers|dx_pointers))$/

/** A blocking finding the clinician fixes in the visit's own codes. */
function namesVisitCode(finding: ClaimFinding): boolean {
  return finding.severity === "blocking" && VISIT_CODE_FIELD.test(finding.field ?? "")
}

/** The visit's codes, editable where the scrub stopped on them. */
function VisitCodesFix({ appointmentId, onSaved }: { appointmentId: string; onSaved: () => void }) {
  const { data: appointment } = useAppointment(appointmentId)
  if (!appointment) return null
  return (
    <div className="rounded-md border border-neutral-200 p-3">
      <VisitCodesSection appointment={appointment} onSaved={onSaved} />
    </div>
  )
}

/** When the payer last answered about the plan this claim is built on. */
function CoverageChecked({ patientId, coverageId }: { patientId: string; coverageId: string }) {
  const { data: coverage } = usePatientCoverage(patientId)
  if (coverage?.id !== coverageId) return null
  const checked = coverage.verified_at
    ? new Date(coverage.verified_at).toLocaleDateString("en-US", {
        month: "short",
        day: "numeric",
        year: "numeric",
      })
    : "Not yet"
  return (
    <>
      <dt className="text-neutral-500">Coverage checked</dt>
      <dd className="text-neutral-900">{checked}</dd>
    </>
  )
}

interface ReviewBodyProps {
  appointmentId: string
  claimId?: string
  onClose: () => void
}

// Stands in for the build failure's message until render, where the visit word is known.
const BUILD_FAILED = "build-failed"

function ReviewBody({ appointmentId, claimId: existingClaimId, onClose }: ReviewBodyProps) {
  const build = useBuildClaim()
  const validate = useValidateClaim()
  // Read once, at open: the queue's refetch hands the row the draft this
  // dialog is building, and re-running the build on that would cancel it.
  const [openedOn] = useState(existingClaimId)
  const [claimId, setClaimId] = useState<string | undefined>(openedOn)
  const visit = useSessionWords()
  const [failure, setFailure] = useState<string | null>(null)
  const [blocked, setBlocked] = useState<ClaimFinding[] | null>(null)
  const [filed, setFiled] = useState(false)
  const claim = useClaim(claimId)

  const { mutateAsync: buildClaim } = build

  // The old claim's refusal stays up until the rebuilt claim replaces it, so
  // File never validates the claim that was just found wanting.
  function rebuild() {
    buildClaim({ appointmentId })
      .then((built) => {
        setClaimId(built.id)
        setBlocked(null)
      })
      .catch(() => setFailure("The claim could not be rebuilt. Try again in a moment."))
  }

  useEffect(() => {
    if (openedOn) return
    let cancelled = false
    buildClaim({ appointmentId })
      .then((built) => {
        if (!cancelled) setClaimId(built.id)
      })
      .catch((error: unknown) => {
        if (cancelled) return
        setFailure(
          error instanceof Error && error.message
            ? error.message
            : BUILD_FAILED,
        )
      })
    return () => {
      cancelled = true
    }
  }, [openedOn, appointmentId, buildClaim])

  async function handleFile() {
    if (!claimId) return
    setBlocked(null)
    try {
      await validate.mutateAsync({ claimId })
      setFiled(true)
    } catch (error) {
      const findings = blockingFindingsFrom(error)
      if (findings) {
        setBlocked(findings)
      } else {
        setFailure("The claim could not be filed. Try again in a moment.")
      }
    }
  }

  const detail = claim.data
  const findings = blocked ?? detail?.findings ?? []
  const hasBlocking = findings.some((f) => f.severity === "blocking")
  const needsProfile = findings.some(namesProfileField)
  const needsCodes = findings.some(namesVisitCode)
  const isDraft = detail?.state === "draft"
  const loading = build.isPending || (claimId !== undefined && claim.isLoading)

  return (
    <>
      {failure && (
        <p role="alert" className="text-sm text-red-700">
          {failure === BUILD_FAILED ? `The claim could not be built from this ${visit.one}.` : failure}
        </p>
      )}

      {loading && !failure && (
        <div className="space-y-2">
          <Skeleton className="h-6 w-2/3" />
          <Skeleton className="h-16 w-full" />
        </div>
      )}

      {detail && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span className="font-mono text-xs text-neutral-600">
              Claim {detail.control_number}
            </span>
            <ClaimStateBadge state={filed ? "validated" : detail.state} />
          </div>

          <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
            <dt className="text-neutral-500">Payer</dt>
            <dd className="text-neutral-900">{detail.payer_name ?? "Unknown payer"}</dd>
            <dt className="text-neutral-500">Total charge</dt>
            <dd className="text-neutral-900">{formatCents(detail.total_charge_cents)}</dd>
            <CoverageChecked patientId={detail.patient_id} coverageId={detail.coverage_id} />
          </dl>

          <ul className="divide-y divide-neutral-100 rounded-md border border-neutral-200 text-sm">
            {detail.lines.map((line) => (
              <li key={line.id} className="flex items-center justify-between px-3 py-2">
                <span className="text-neutral-900">
                  {line.cpt}
                  {line.modifiers.length > 0 && (
                    <span className="text-neutral-500"> {line.modifiers.join(" ")}</span>
                  )}
                  <span className="ml-2 text-xs text-neutral-500">
                    {formatIsoDate(line.service_date)}
                  </span>
                </span>
                <span className="text-neutral-900">{formatCents(line.charge_cents)}</span>
              </li>
            ))}
          </ul>

          {filed ? (
            <p className="text-sm text-emerald-800">
              Queued to send. Follow it on the{" "}
              <Link href={`/dashboard/billing/claims/${detail.id}`} className="underline">
                claim page
              </Link>
              .
            </p>
          ) : (
            <>
              <ClaimFindings
                findings={findings}
                emptyText="Nothing stops this claim from being filed."
              />
              {needsProfile && (
                <p className="text-sm text-neutral-700" data-testid="fix-profile-link">
                  What&rsquo;s missing about who files the claim lives on your{" "}
                  <Link href={BILLING_PROFILE_SETTINGS_PATH} className="underline">
                    practice profile
                  </Link>
                  . Fill it in there, then rebuild the claim.
                </p>
              )}
              {needsCodes && <VisitCodesFix appointmentId={appointmentId} onSaved={rebuild} />}
            </>
          )}
        </div>
      )}

      <DialogFooter>
        <Button variant="outline" onClick={onClose}>
          {filed ? "Done" : "Not now"}
        </Button>
        {!filed && (
          <Button
            data-testid="review-and-file"
            onClick={handleFile}
            disabled={!detail || !isDraft || hasBlocking || validate.isPending}
          >
            {validate.isPending ? "Filing…" : "Review and file"}
          </Button>
        )}
      </DialogFooter>
    </>
  )
}
