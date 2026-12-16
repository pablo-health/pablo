// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The Rate section of the chart's Billing tab: the fee that applies to this
 * client, and their own per-session rate and sliding-scale note.
 *
 * A blank amount saves as `null`, which returns the client to the appointment
 * type's fee; charges and superbills resolve the rate on the server.
 */

"use client"

import { useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { AlertCircle } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Skeleton } from "@/components/ui/skeleton"
import { Textarea } from "@/components/ui/textarea"
import { useAppointmentTypes } from "@/hooks/useAppointmentTypes"
import { allows, usePatient, useUpdatePatient } from "@/hooks/usePatients"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"
import { queryKeys } from "@/lib/api/queryKeys"
import { centsToDollars, dollarsToCents, formatCents } from "@/lib/money"
import type { PatientResponse } from "@/types/patients"

const NOTE_MAX = 2000

export function ClientRateSection({ patientId }: { patientId: string }) {
  const patient = usePatient(patientId)
  if (!patient.data) return <Skeleton className="h-32 w-full" />
  return <RateForm key={patient.data.id} patient={patient.data} />
}

function DefaultFees() {
  const { data } = useAppointmentTypes()
  if (!data) return null
  const priced = data.data.flatMap((type) =>
    type.default_fee_cents == null ? [] : [{ ...type, fee: type.default_fee_cents }],
  )
  if (priced.length === 0) {
    return <p className="text-sm text-neutral-600">No fee is set on your appointment types.</p>
  }
  return (
    <div className="text-sm text-neutral-600">
      <p>The appointment type&rsquo;s fee applies:</p>
      <ul className="mt-1 space-y-0.5">
        {priced.map((type) => (
          <li key={type.id}>
            {type.name}: {formatCents(type.fee)}
          </li>
        ))}
      </ul>
    </div>
  )
}

function RateForm({ patient }: { patient: PatientResponse }) {
  const people = usePeopleTerm()
  const visit = useSessionWords()
  const queryClient = useQueryClient()
  const updatePatient = useUpdatePatient()
  const savedRate = patient.rate_cents ?? null
  const savedNote = patient.sliding_scale_note ?? ""
  const [amount, setAmount] = useState(savedRate == null ? "" : centsToDollars(savedRate))
  const [note, setNote] = useState(savedNote)
  const [problem, setProblem] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  const blank = amount.trim() === ""
  const rateCents = blank ? null : dollarsToCents(amount)
  const invalid = !blank && rateCents == null
  const changed = invalid || rateCents !== savedRate || note.trim() !== savedNote

  async function handleSave() {
    setSaved(false)
    if (invalid) {
      setProblem("Enter an amount, like 90 or 90.00, or leave it blank.")
      return
    }
    setProblem(null)
    try {
      await updatePatient.mutateAsync({
        patientId: patient.id,
        data: { rate_cents: rateCents, sliding_scale_note: note.trim() || null },
      })
      // The charge preview reads the rate on the server.
      await queryClient.invalidateQueries({
        queryKey: queryKeys.payments.byPatientAll(patient.id),
      })
      setSaved(true)
    } catch {
      setProblem("The rate could not be saved. Try again.")
    }
  }

  const applies =
    savedRate == null ? (
      <DefaultFees />
    ) : (
      <p className="text-sm text-neutral-600">
        This {people.one}&rsquo;s own rate applies: {formatCents(savedRate)} per {visit.one}.
      </p>
    )

  if (!allows(patient, "edit_rates")) {
    return (
      <div className="space-y-2">
        {applies}
        {savedNote && <p className="text-sm text-neutral-600">Sliding scale: {savedNote}</p>}
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {applies}
      <div className="space-y-1.5">
        <Label htmlFor="client-rate-amount">This {people.one} pays</Label>
        <div className="flex items-center gap-2">
          <span className="text-sm text-muted-foreground">$</span>
          <Input
            id="client-rate-amount"
            value={amount}
            onChange={(event) => {
              setAmount(event.target.value)
              setSaved(false)
            }}
            inputMode="decimal"
            placeholder="Default"
            className="max-w-32"
          />
          <span className="text-sm text-muted-foreground">per {visit.one}</span>
        </div>
        <p className="text-xs text-neutral-500">Leave blank to use the appointment type&rsquo;s fee.</p>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="client-rate-note">Sliding-scale note</Label>
        <Textarea
          id="client-rate-note"
          value={note}
          onChange={(event) => {
            setNote(event.target.value)
            setSaved(false)
          }}
          maxLength={NOTE_MAX}
          placeholder="Optional"
        />
      </div>
      {problem && (
        <p role="alert" className="flex items-start gap-2 text-sm text-red-600">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          {problem}
        </p>
      )}
      <div className="flex items-center gap-3">
        <Button onClick={handleSave} disabled={!changed || updatePatient.isPending}>
          Save rate
        </Button>
        {saved && !changed && (
          <span role="status" className="text-sm text-neutral-600">
            Saved
          </span>
        )}
      </div>
    </div>
  )
}
