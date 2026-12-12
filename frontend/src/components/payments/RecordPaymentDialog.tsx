// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * RecordPaymentDialog
 *
 * Write down money the practice already has — a cheque at the end of a
 * session, cash, a transfer. Nothing is charged here and no card is needed,
 * which is the point: a practice that does not keep clients' cards on file
 * has no other way to say it was paid.
 *
 * Card is deliberately absent from the picker. A card payment is recorded
 * when it goes through, and a hand-written one would read identically on a
 * statement while having no charge behind it. The server refuses it too.
 *
 * The amount defaults to the balance but is not capped at it; with no balance
 * (a role that does not see the client's amounts) it starts empty. Paying ahead
 * for a block of sessions is ordinary, and the credit it leaves is real —
 * clamping it here would make the ledger disagree with the bank.
 *
 * "For" names the signed, unbilled visit being paid, which settles it. Only
 * the visit's full rate can settle it (the server refuses anything else), so
 * a different amount moves the choice to "No specific visit". A visit with a
 * claim a payer has (anything but an original draft or a void) is not offered:
 * the payer's answer bills the client's share.
 */

"use client"

import { useMemo, useState } from "react"
import { useSearchParams } from "next/navigation"
import { AlertCircle, Banknote } from "lucide-react"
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import { useReadOnlyMode } from "@/lib/access/readOnlyMode"
import { useUnbilledQueue } from "@/hooks/useBilling"
import { useRecordPayment } from "@/hooks/usePayments"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { formatInUserTimeZone, useUserTimeZone } from "@/hooks/usePreferences"
import { centsToDollars, dollarsToCents, formatCents } from "@/lib/money"
import { ApiError } from "@/lib/api/client"
import { RECORDABLE_PAYMENT_METHODS } from "@/types/payments"
import type { RecordPaymentRequest } from "@/types/payments"

type RecordableMethod = RecordPaymentRequest["method"]

const METHOD_LABELS: Record<RecordableMethod, string> = {
  cash: "Cash",
  check: "Check",
  other: "Something else",
}

/** Only `other` has to be labelled — the rest are already self-describing.
 *
 * None of these may repeat the select's own label. Two controls answering to
 * the same name is ambiguous to anything addressing the form by label, a
 * screen reader included. */
const REFERENCE_LABELS: Record<RecordableMethod, string> = {
  cash: "Reference",
  check: "Check number",
  other: "Details",
}

const REFERENCE_PLACEHOLDERS: Record<RecordableMethod, string> = {
  cash: "Optional",
  check: "Optional — e.g. 1042",
  other: "e.g. Zelle, 14 Mar",
}

const NO_VISIT = "none"

interface PayableVisit {
  appointmentId: string
  sessionDate: string
  rateCents: number
}

/** This client's signed, unbilled visits that have a rate and no claim a payer has, oldest first. */
function usePayableVisits(patientId: string): PayableVisit[] {
  const { data } = useUnbilledQueue()
  return useMemo(() => {
    const visits: PayableVisit[] = []
    for (const item of data?.items ?? []) {
      if (item.patient_id !== patientId || !item.appointment_id || !item.amount_cents) continue
      const claim = item.claim
      const originalDraft = claim?.state === "draft" && claim.frequency_code === "1"
      if (claim !== null && claim.frequency_code !== "8" && !originalDraft) continue
      visits.push({
        appointmentId: item.appointment_id,
        sessionDate: item.session_date,
        rateCents: item.amount_cents,
      })
    }
    return visits.sort((a, b) => a.sessionDate.localeCompare(b.sessionDate))
  }, [data, patientId])
}

interface RecordPaymentDialogProps {
  patientId: string
  /** Null when the caller's role does not see the client's amounts. */
  balanceCents: number | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

/** The "Record payment" button and its dialog; nothing in read-only mode. */
export function RecordPaymentAction({
  patientId,
  balanceCents,
}: Pick<RecordPaymentDialogProps, "patientId" | "balanceCents">) {
  const { readOnly } = useReadOnlyMode()
  const [open, setOpen] = useState(false)
  if (readOnly) return null
  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)}>
        <Banknote className="mr-2 h-4 w-4" />
        Record payment
      </Button>
      <RecordPaymentDialog
        patientId={patientId}
        balanceCents={balanceCents}
        open={open}
        onOpenChange={setOpen}
      />
    </>
  )
}

export function RecordPaymentDialog({
  patientId,
  balanceCents,
  open,
  onOpenChange,
}: RecordPaymentDialogProps) {
  // The form lives inside the content, which unmounts on close: its state
  // starts fresh each time, and the unbilled list is fetched only while open.
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <RecordPaymentForm
          patientId={patientId}
          balanceCents={balanceCents}
          onDone={() => onOpenChange(false)}
        />
      </DialogContent>
    </Dialog>
  )
}

function RecordPaymentForm({
  patientId,
  balanceCents,
  onDone,
}: {
  patientId: string
  balanceCents: number | null
  onDone: () => void
}) {
  const recordPayment = useRecordPayment()
  const people = usePeopleTerm()
  const timeZone = useUserTimeZone()
  const visits = usePayableVisits(patientId)
  const requestedVisit = useSearchParams()?.get("visit")
  // Both null until the clinician touches them, so the defaults below can
  // follow the visit list as it arrives.
  const [chosenVisit, setChosenVisit] = useState<string | null>(null)
  const [typedAmount, setTypedAmount] = useState<string | null>(null)
  const [method, setMethod] = useState<RecordableMethod | "">("")
  const [reference, setReference] = useState("")
  const [note, setNote] = useState("")
  const [problem, setProblem] = useState<string | null>(null)

  // A requested visit that is not payable here gets no visit, never a different one.
  const defaultVisit = requestedVisit
    ? visits.find((v) => v.appointmentId === requestedVisit)
    : visits[0]
  const visitId = chosenVisit ?? defaultVisit?.appointmentId ?? NO_VISIT
  const visit = visits.find((v) => v.appointmentId === visitId)
  // Without a visit the amount defaults to the balance, but only when one is
  // owed: a client in credit would otherwise see a negative figure pre-filled.
  const amount =
    typedAmount ??
    (visit
      ? centsToDollars(visit.rateCents)
      : balanceCents === null
        ? ""
        : centsToDollars(Math.max(balanceCents, 0)))

  function chooseVisit(value: string) {
    setChosenVisit(value)
    setTypedAmount(value === NO_VISIT ? amount : null)
  }

  function typeAmount(value: string) {
    // Pin the visit shown now, so a list that arrives later can't switch it.
    setChosenVisit(visitId)
    setTypedAmount(value)
  }

  function leaveAmount() {
    if (visit && dollarsToCents(amount) !== visit.rateCents) setChosenVisit(NO_VISIT)
  }

  function handleSubmit() {
    const amountCents = dollarsToCents(amount)
    if (amountCents === null || amountCents <= 0) {
      setProblem("Enter a dollar amount, like 150.00.")
      return
    }
    if (!method) {
      setProblem("Choose how the money arrived.")
      return
    }
    if (method === "other" && !reference.trim()) {
      setProblem("Say what this payment was.")
      return
    }
    setProblem(null)
    recordPayment.mutate(
      {
        patientId,
        data: {
          amount_cents: amountCents,
          method,
          reference: reference.trim() || undefined,
          note: note.trim() || undefined,
          appointment_id:
            visit && amountCents === visit.rateCents ? visit.appointmentId : undefined,
        },
      },
      {
        onSuccess: onDone,
        onError: (error) => {
          setProblem(
            error instanceof ApiError && error.message
              ? error.message
              : "The payment could not be recorded.",
          )
        },
      },
    )
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Record a payment</DialogTitle>
        <DialogDescription>
          Money you have already taken. Nothing is charged here.
        </DialogDescription>
      </DialogHeader>
      <div className="space-y-4">
        {visits.length > 0 && (
          <div className="space-y-1.5">
            <Label htmlFor="record-payment-visit">For</Label>
            <Select value={visitId} onValueChange={chooseVisit}>
              <SelectTrigger id="record-payment-visit" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {visits.map((v) => (
                  <SelectItem key={v.appointmentId} value={v.appointmentId}>
                    {formatInUserTimeZone(v.sessionDate, timeZone, {
                      month: "short",
                      day: "numeric",
                      year: "numeric",
                    })}{" "}
                    · {formatCents(v.rateCents)}
                  </SelectItem>
                ))}
                <SelectItem value={NO_VISIT}>No specific visit</SelectItem>
              </SelectContent>
            </Select>
          </div>
        )}
        <div className="space-y-1.5">
          <Label htmlFor="record-payment-amount">Amount</Label>
          <div className="flex items-center gap-2">
            <span className="text-sm text-muted-foreground">$</span>
            <Input
              id="record-payment-amount"
              value={amount}
              onChange={(event) => typeAmount(event.target.value)}
              onBlur={leaveAmount}
              inputMode="decimal"
            />
          </div>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="record-payment-method">How it arrived</Label>
          <Select
            value={method}
            onValueChange={(value) => setMethod(value as RecordableMethod)}
          >
            <SelectTrigger id="record-payment-method" className="w-full">
              <SelectValue placeholder="Choose one" />
            </SelectTrigger>
            <SelectContent>
              {RECORDABLE_PAYMENT_METHODS.map((value) => (
                <SelectItem key={value} value={value}>
                  {METHOD_LABELS[value]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {method && (
          <div className="space-y-1.5">
            <Label htmlFor="record-payment-reference">{REFERENCE_LABELS[method]}</Label>
            <Input
              id="record-payment-reference"
              value={reference}
              onChange={(event) => setReference(event.target.value)}
              placeholder={REFERENCE_PLACEHOLDERS[method]}
              maxLength={64}
            />
          </div>
        )}
        <div className="space-y-1.5">
          <Label htmlFor="record-payment-note">Note</Label>
          <Textarea
            id="record-payment-note"
            value={note}
            onChange={(event) => setNote(event.target.value)}
            placeholder={`Optional — shown on this ${people.one}'s ledger, never sent to a payer.`}
          />
        </div>
        {problem && (
          <p role="alert" className="flex items-start gap-2 text-sm text-red-600">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            {problem}
          </p>
        )}
      </div>
      <DialogFooter>
        <Button variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button onClick={handleSubmit} disabled={recordPayment.isPending}>
          {recordPayment.isPending ? "Recording..." : "Record payment"}
        </Button>
      </DialogFooter>
    </>
  )
}
