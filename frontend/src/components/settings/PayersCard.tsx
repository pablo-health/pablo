// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * PayersCard
 *
 * The practice's insurance payers and, per payer, the three deadlines a claim
 * against it lives under. The defaults are the common floor; a practice's
 * participation agreement can say otherwise, and this is where it says so.
 *
 * Each payer also carries two related but separate things. What the practice
 * wants Pablo doing with it — check eligibility, file claims, receive
 * remittances, any combination — and where it stands with the payer for each
 * of those: the enrollment requests filed through the clearinghouse and what
 * the payer is waiting on, with an "Enroll with payer" button that files what
 * has been asked for and is not on file yet. "Check for updates" polls every
 * open request across every payer in one pass and says what changed,
 * including nothing.
 *
 * Changing any of it is for the practice owner or an admin, as the server
 * requires (`require_practice_admin`). Anyone else sees the same list and the
 * same statuses read-only, and can still check for updates, which only reads.
 */

"use client"

import { ChevronDown, ChevronUp, Plus } from "lucide-react"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { AddPayerFromDirectory } from "@/components/settings/AddPayerFromDirectory"
import { EnrollmentTaskForm } from "@/components/settings/EnrollmentTaskForm"
import {
  PracticeAdminAccessNote,
  usePracticeAdminAccess,
} from "@/components/settings/practiceAdminAccess"
import { RemittanceCutoverDialog } from "@/components/settings/RemittanceCutoverDialog"
import { SettingsCard } from "@/components/settings/ui"
import {
  useCreatePayer,
  usePayerEnrollments,
  usePayers,
  useRefreshPayerEnrollments,
  useRequestPayerEnrollments,
  useUpdatePayer,
} from "@/hooks/useCoverage"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { type PeopleWords, sessionWords } from "@/lib/peopleTerm"
import type {
  EnrollmentRequestStatus,
  EnrollmentStatus,
  EnrollmentTransactionType,
  PayerEnrollmentResponse,
  PayerResponse,
  UpdatePayerRequest,
} from "@/types/coverage"

export const DEADLINE_HELP =
  "From your participation agreement; the defaults are the common floor."

export const ENROLLMENT_HELP =
  "Filed through your clearinghouse account, for what you've ticked above. Remittance always needs an enrollment; claims and eligibility only when the payer says so."

export const REMITTANCE_WARNING =
  "Enrolling for remittances moves this payer's ERAs to Pablo. They stop arriving wherever they arrive today \u2014 your old clearinghouse, or your billing service."

type DeadlineField = "timely_filing_days" | "corrected_claim_days" | "appeal_days"

const DEADLINES: { field: DeadlineField; label: string }[] = [
  { field: "timely_filing_days", label: "Timely filing (days)" },
  { field: "corrected_claim_days", label: "Corrected claim (days)" },
  { field: "appeal_days", label: "Appeal (days)" },
]

export const ENROLLMENT_STATUS_LABELS: Record<EnrollmentStatus, string> = {
  none: "Not enrolled",
  filed: "Enrollment filed",
  pending: "Enrollment in progress",
  active: "Enrolled",
  error: "Enrollment rejected",
}

const TRANSACTION_LABELS: Record<EnrollmentTransactionType, string> = {
  "837P": "Claims",
  "270": "Eligibility",
  "835": "Remittance",
}

/**
 * The statuses a request can still move out of. While it is in one of these
 * the clearinghouse has something to show about it — what it is waiting for,
 * and what has been sent — and that panel stays. `live`, `rejected` and
 * `canceled` are finished; there is nothing left to ask.
 */
const IN_FLIGHT: EnrollmentRequestStatus[] = [
  "draft",
  "stedi_action_required",
  "provider_action_required",
  "provisioning",
]

const REQUEST_STATUS_LABELS: Record<EnrollmentRequestStatus, string> = {
  draft: "Draft",
  stedi_action_required: "Submitted",
  provider_action_required: "Needs your action",
  provisioning: "With the payer",
  live: "Live",
  rejected: "Rejected",
  canceled: "Canceled",
}

function EnrollmentRequestRow({
  payerRowId,
  request,
  canEdit,
}: {
  payerRowId: string
  request: PayerEnrollmentResponse
  canEdit: boolean
}) {
  const needsAction = request.status === "provider_action_required"
  return (
    <li className="py-1.5">
      <div className="flex items-baseline justify-between gap-3 text-sm">
        <span className="text-foreground">{TRANSACTION_LABELS[request.transaction_type]}</span>
        <span className={needsAction ? "font-semibold text-foreground" : "text-muted-foreground"}>
          {REQUEST_STATUS_LABELS[request.status]}
        </span>
      </div>
      {/* The payer's ask, verbatim, above the form that answers it: the row
          carries the clearinghouse's note about why, which no task field
          has anywhere to put. */}
      {request.instructions && (
        <p className="mt-1 whitespace-pre-line text-[12.5px] text-muted-foreground">
          {request.instructions}
        </p>
      )}
      {IN_FLIGHT.includes(request.status) && (
        <EnrollmentTaskForm
          payerRowId={payerRowId}
          transactionType={request.transaction_type}
          canEdit={canEdit}
        />
      )}
    </li>
  )
}

type EnrollField = "enroll_eligibility" | "enroll_claims" | "enroll_remittance"

/** `weighty` marks the one whose help is a consequence rather than a description. */
function enrollChoices(
  people: PeopleWords,
): { field: EnrollField; label: string; help: string; weighty?: true }[] {
  return [
    {
      field: "enroll_eligibility",
      label: "Check eligibility",
      help: `Ask this payer what a ${people.one}'s plan covers, before the ${sessionWords(people.term).one}.`,
    },
    {
      field: "enroll_claims",
      label: "File claims",
      help: "Send this payer your claims from Pablo.",
    },
    {
      field: "enroll_remittance",
      label: "Receive remittances (ERAs)",
      help: REMITTANCE_WARNING,
      weighty: true,
    },
  ]
}

/**
 * What the practice wants Pablo doing with this payer.
 *
 * Separate from what the payer requires, which the enrollment panel below
 * reports. One press of "Enroll with payer" used to file all three together,
 * and the remittance one moves money information: a practice with a billing
 * service downstream stops receiving the ERAs its biller posts payments from.
 * So remittance starts off, and the sentence saying what moves sits under it
 * whether it is ticked or not — unticked, that sentence is the reason.
 */
function PayerTransactionChoice({
  payer,
  onChange,
  canEdit,
}: {
  payer: PayerResponse
  onChange: (patch: UpdatePayerRequest) => void
  canEdit: boolean
}) {
  const people = usePeopleTerm()
  return (
    <fieldset className="m-0 border-0 p-0">
      <legend className="mb-1.5 p-0 text-sm font-semibold text-foreground">
        What should Pablo do with this payer?
      </legend>
      <div className="space-y-2">
        {enrollChoices(people).map(({ field, label, help, weighty }) => (
          <div key={field} className="flex items-start gap-2.5">
            <Checkbox
              id={`${field}-${payer.id}`}
              checked={payer[field]}
              disabled={!canEdit}
              onCheckedChange={(checked) => onChange({ [field]: checked === true })}
              className="mt-0.5"
            />
            <div className="grid gap-0.5">
              <Label htmlFor={`${field}-${payer.id}`} className="font-normal">
                {label}
              </Label>
              {/* Three grey lines read as three descriptions, and one of them
                  is not a description. */}
              <p
                className={
                  weighty ? "text-[12.5px] text-amber-800" : "text-[12.5px] text-muted-foreground"
                }
              >
                {help}
              </p>
            </div>
          </div>
        ))}
      </div>
    </fieldset>
  )
}

function PayerEnrollments({ payer, canEdit }: { payer: PayerResponse; canEdit: boolean }) {
  const { data } = usePayerEnrollments(payer.id)
  const request = useRequestPayerEnrollments()
  const requests = data?.data ?? []
  const error = request.error instanceof Error ? request.error.message : null
  const nothingChosen =
    !payer.enroll_eligibility && !payer.enroll_claims && !payer.enroll_remittance
  const [confirmingCutover, setConfirmingCutover] = useState(false)

  function file() {
    request.mutate({ payerRowId: payer.id }, { onSuccess: () => setConfirmingCutover(false) })
  }

  // Remittances are the only choice here with a consequence outside Pablo, so
  // they get asked for on their own. Everything else files on the press, as it
  // always did — gating eligibility and claims behind a remittance
  // confirmation would teach her to click through it.
  function enroll() {
    if (payer.enroll_remittance) {
      setConfirmingCutover(true)
      return
    }
    file()
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-semibold text-foreground">
          {ENROLLMENT_STATUS_LABELS[data?.enrollment_status ?? payer.enrollment_status]}
        </span>
        {canEdit && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={enroll}
            disabled={request.isPending || nothingChosen}
          >
            Enroll with payer
          </Button>
        )}
      </div>

      {/* Mounted only while she is actually confirming. It reads the billing
          profile to show the identity the request goes under, and every payer
          row rendering that read — to show nothing — would be a fetch per row
          for a screen almost nobody opens. */}
      {confirmingCutover && (
        <RemittanceCutoverDialog
          payer={payer}
          open
          onOpenChange={setConfirmingCutover}
          onConfirm={file}
          pending={request.isPending}
        />
      )}
      {requests.length > 0 && (
        <ul className="m-0 list-none divide-y divide-border p-0">
          {requests.map((r) => (
            <EnrollmentRequestRow
              key={r.transaction_type}
              payerRowId={payer.id}
              request={r}
              canEdit={canEdit}
            />
          ))}
        </ul>
      )}
      {error && <p className="text-[12.5px] text-destructive">{error}</p>}
      <p className="text-[12.5px] text-muted-foreground">{ENROLLMENT_HELP}</p>
    </div>
  )
}

function PayerRow({
  payer,
  open,
  onToggle,
  onChange,
  canEdit,
}: {
  payer: PayerResponse
  open: boolean
  onToggle: () => void
  onChange: (patch: UpdatePayerRequest) => void
  canEdit: boolean
}) {
  function commitDays(field: DeadlineField, raw: string) {
    const days = Number(raw)
    if (Number.isInteger(days) && days > 0 && days !== payer[field]) onChange({ [field]: days })
  }

  return (
    <li className="border-t border-border first:border-t-0">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="flex w-full items-center justify-between gap-3 border-0 bg-transparent px-0 py-3 text-left"
      >
        <span>
          <span className="block text-sm font-semibold text-foreground">{payer.name}</span>
          <span className="block text-[12.5px] text-muted-foreground">
            Payer ID {payer.payer_id} · files within {payer.timely_filing_days} days ·{" "}
            {ENROLLMENT_STATUS_LABELS[payer.enrollment_status]}
          </span>
        </span>
        {open ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
      </button>
      {open && (
        <div className="space-y-3 pb-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor={`payer-name-${payer.id}`}>Name</Label>
              <Input
                id={`payer-name-${payer.id}`}
                defaultValue={payer.name}
                readOnly={!canEdit}
                aria-readonly={!canEdit}
                onBlur={(e) => {
                  const name = e.target.value.trim()
                  if (name && name !== payer.name) onChange({ name })
                }}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor={`payer-id-${payer.id}`}>Payer ID</Label>
              <Input
                id={`payer-id-${payer.id}`}
                defaultValue={payer.payer_id}
                readOnly={!canEdit}
                aria-readonly={!canEdit}
                onBlur={(e) => {
                  const payerId = e.target.value.trim()
                  if (payerId && payerId !== payer.payer_id) onChange({ payer_id: payerId })
                }}
              />
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            {DEADLINES.map(({ field, label }) => (
              <div key={field} className="grid gap-1.5">
                <Label htmlFor={`${field}-${payer.id}`}>{label}</Label>
                <Input
                  id={`${field}-${payer.id}`}
                  type="number"
                  min={1}
                  defaultValue={payer[field]}
                  readOnly={!canEdit}
                  aria-readonly={!canEdit}
                  onBlur={(e) => commitDays(field, e.target.value)}
                />
              </div>
            ))}
          </div>
          <p className="text-[12.5px] text-muted-foreground">{DEADLINE_HELP}</p>
          <PayerTransactionChoice payer={payer} onChange={onChange} canEdit={canEdit} />
          <PayerEnrollments payer={payer} canEdit={canEdit} />
        </div>
      )}
    </li>
  )
}

function refreshSummary(result: { changed: number; throttled: boolean; checked_at: string }) {
  const when = new Date(result.checked_at).toLocaleString()
  const prefix = result.throttled ? `Checked ${when}` : `Checked just now`
  if (result.changed === 0) return `${prefix} — nothing has moved yet.`
  const count = result.changed === 1 ? "1 enrollment" : `${result.changed} enrollments`
  return `${prefix} — ${count} changed.`
}

function RefreshEnrollmentsControl() {
  const refresh = useRefreshPayerEnrollments()
  const error = refresh.error instanceof Error ? refresh.error.message : null

  return (
    <div className="mb-3 flex items-center justify-between gap-3 rounded-lg border border-border bg-muted/30 px-3 py-2.5">
      <p className="text-[12.5px] text-muted-foreground">
        {error
          ? error
          : refresh.data
            ? refreshSummary(refresh.data)
            : "Check your clearinghouse account for updates on open enrollments."}
      </p>
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={() => refresh.mutate()}
        disabled={refresh.isPending}
      >
        Check for updates
      </Button>
    </div>
  )
}

export function PayersCard() {
  const { data } = usePayers()
  const people = usePeopleTerm()
  const createPayer = useCreatePayer()
  const updatePayer = useUpdatePayer()
  const { canEdit, note } = usePracticeAdminAccess()
  const [openId, setOpenId] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [newName, setNewName] = useState("")

  const payers = data?.data ?? []

  /**
   * Add a payer, from wherever its name and id came from.
   *
   * The directory is the ordinary path and hand-entry is the fallback, but both
   * create the same row the same way — a second create path would be a second
   * set of rules about what a payer row is.
   */
  function handleAdd(name: string, payerId: string) {
    if (!name || !payerId) return
    createPayer.mutate(
      { name, payer_id: payerId },
      {
        onSuccess: (created) => {
          setAdding(false)
          setOpenId(created.id)
        },
      }
    )
  }

  return (
    <SettingsCard
      title="Insurance payers"
      description="Who you file claims with, and the deadlines each one holds you to."
      flush
    >
      <div className="px-[22px] pt-1.5 pb-5">
        {note && (
          <div className="mb-3">
            <PracticeAdminAccessNote note={note} />
          </div>
        )}
        <RefreshEnrollmentsControl />
        {payers.length === 0 && !adding && (
          <p className="py-3 text-sm text-muted-foreground">
            No payers yet. One is added the first time a {people.one}&apos;s coverage names it
            {canEdit ? ", or add one here." : "."}
          </p>
        )}
        <ul className="m-0 list-none p-0">
          {payers.map((payer) => (
            <PayerRow
              key={payer.id}
              payer={payer}
              open={openId === payer.id}
              onToggle={() => setOpenId(openId === payer.id ? null : payer.id)}
              onChange={(patch) => updatePayer.mutate({ id: payer.id, data: patch })}
              canEdit={canEdit}
            />
          ))}
        </ul>
        {!canEdit ? null : adding ? (
          <AddPayerFromDirectory
            pending={createPayer.isPending}
            onPick={(match) => handleAdd(match.name, match.payer_id)}
            onManual={(name, payerId) => handleAdd(name, payerId)}
            onCancel={() => setAdding(false)}
          />
        ) : (
          <div className="mt-2">
            <Button type="button" size="sm" onClick={() => setAdding(true)}>
              <Plus className="h-4 w-4" />
              Add a payer
            </Button>
          </div>
        )}
      </div>
    </SettingsCard>
  )
}
