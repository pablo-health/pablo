// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * The billing codes on one visit: the service code with its units and
 * modifiers, and the diagnoses, primary first. Claims and superbills are built
 * from these. An uncoded visit starts from its type's service code, which the
 * practice set itself; nothing is read from the note.
 */

import { useId, useState } from "react"
import { useFilesClaims } from "./billingSlots.extensions"
import { VisitBillingQuestion } from "./VisitBillingQuestion"
import { useAppointmentTypes } from "@/hooks/useAppointmentTypes"
import { useUpdateAppointment } from "@/hooks/useAppointments"
import { usePatientAbility } from "@/hooks/usePatients"
import { useUserProfile } from "@/hooks/useUserProfile"
import {
  COMMON_SERVICE_CODES,
  describeServiceCode,
  normalizeServiceCode,
} from "@/lib/serviceCodes"
import type { AppointmentResponse, UpdateAppointmentRequest } from "@/types/scheduling"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"

/** "f41.1, F32.9" → ["F41.1", "F32.9"]: commas or spaces, in the order typed. */
export function splitCodes(raw: string): string[] {
  return raw
    .split(/[\s,]+/)
    .map((code) => code.trim().toUpperCase())
    .filter(Boolean)
}

/** What a save sends: only fields with a value, since an omitted field is left as it is. */
export function codesToSave(fields: {
  serviceCode: string
  units: string
  modifiers: string
  diagnoses: string
}): UpdateAppointmentRequest {
  const serviceCode = normalizeServiceCode(fields.serviceCode)
  const units = Number.parseInt(fields.units, 10)
  return {
    ...(serviceCode ? { service_code: serviceCode } : {}),
    ...(units >= 1 ? { unit_count: units } : {}),
    modifiers: splitCodes(fields.modifiers),
    diagnosis_codes: splitCodes(fields.diagnoses),
  }
}

interface VisitCodesEditorProps {
  appointment: AppointmentResponse
  /** Called after the codes are saved on the visit. */
  onSaved?: (saved: AppointmentResponse) => void
}

/**
 * The editor, shown only where the practice files claims, the caller's role may
 * code, and the visit is on the caller's own calendar: the server refuses the rest.
 * Anyone else sees only an open billing question, without its choices.
 */
export function VisitCodesSection(props: VisitCodesEditorProps) {
  const filesClaims = useFilesClaims() === true
  const mayCode = usePatientAbility(props.appointment.patient_id, "code_visit", {
    untilLoaded: false,
  })
  const { data: me } = useUserProfile()
  const ownVisit = me !== undefined && me.id === props.appointment.user_id
  if (!filesClaims) return null
  if (!mayCode || !ownVisit) return <VisitBillingQuestion appointmentId={props.appointment.id} />
  return <VisitCodesEditor {...props} />
}

function VisitCodesEditor({ appointment, onSaved }: VisitCodesEditorProps) {
  const ids = useId()
  const { data: types } = useAppointmentTypes()
  const update = useUpdateAppointment()
  const typeCode = types?.data.find((t) => t.id === appointment.appointment_type_id)?.cpt
  // null until edited, so a type list that loads late still fills the field.
  const [serviceCode, setServiceCode] = useState<string | null>(null)
  const [units, setUnits] = useState(String(appointment.unit_count ?? 1))
  const [modifiers, setModifiers] = useState((appointment.modifiers ?? []).join(", "))
  const [diagnoses, setDiagnoses] = useState((appointment.diagnosis_codes ?? []).join(", "))
  const [saved, setSaved] = useState(false)
  const code = serviceCode ?? appointment.service_code ?? typeCode ?? ""
  const known = describeServiceCode(code)

  function save() {
    setSaved(false)
    update.mutate(
      {
        appointmentId: appointment.id,
        data: codesToSave({ serviceCode: code, units, modifiers, diagnoses }),
      },
      {
        onSuccess: (result) => {
          setSaved(true)
          onSaved?.(result)
        },
      },
    )
  }

  return (
    <fieldset className="grid gap-3" data-testid="visit-codes">
      <legend className="text-sm font-semibold text-neutral-900">Billing codes</legend>
      <VisitBillingQuestion appointmentId={appointment.id} />
      <div className="grid grid-cols-[1fr_5rem] gap-3">
        <div className="grid gap-1 text-sm">
          <label htmlFor={`${ids}-code`}>Service code</label>
          <Input
            id={`${ids}-code`}
            list={`${ids}-codes`}
            value={code}
            maxLength={10}
            placeholder="90837"
            onChange={(e) => setServiceCode(e.target.value)}
          />
          <datalist id={`${ids}-codes`}>
            {COMMON_SERVICE_CODES.map((c) => (
              <option key={c.code} value={c.code}>
                {c.description}
              </option>
            ))}
          </datalist>
          {known && <small className="text-xs text-neutral-500">{known}</small>}
        </div>
        <label className="grid gap-1 text-sm">
          Units
          <Input
            type="number"
            min={1}
            value={units}
            onChange={(e) => setUnits(e.target.value)}
          />
        </label>
      </div>
      <label className="grid gap-1 text-sm">
        Modifiers
        <Input
          value={modifiers}
          placeholder="Optional, such as 95"
          onChange={(e) => setModifiers(e.target.value)}
        />
      </label>
      <div className="grid gap-1 text-sm">
        <label htmlFor={`${ids}-dx`}>Diagnoses</label>
        <Input
          id={`${ids}-dx`}
          value={diagnoses}
          placeholder="F41.1, F32.9"
          onChange={(e) => setDiagnoses(e.target.value)}
        />
        <small className="text-xs text-neutral-500">ICD-10 codes, primary first.</small>
      </div>
      {update.error && (
        <p role="alert" className="text-sm text-red-700">
          {update.error.message || "The codes could not be saved. Try again in a moment."}
        </p>
      )}
      <div className="flex items-center gap-3">
        <Button type="button" size="sm" onClick={save} disabled={update.isPending || !code.trim()}>
          {update.isPending ? "Saving…" : "Save codes"}
        </Button>
        {saved && !update.isPending && <span className="text-sm text-emerald-800">Saved.</span>}
      </div>
    </fieldset>
  )
}
