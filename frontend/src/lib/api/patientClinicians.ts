// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Who treats a client. Reading is for anyone treating them; changes are for
 * the practice owner, an admin or the primary clinician (404 for anyone else).
 */

import { del, get, post, put } from "./client"

export type ClinicianRole = "primary" | "co_treating" | "supervisor" | "covering"

export interface PatientClinician {
  user_id: string
  name: string | null
  role: ClinicianRole
}

export interface PatientCliniciansResponse {
  clinicians: PatientClinician[]
  can_manage: boolean
  /** The practice's clinicians to choose from; empty unless `can_manage`. */
  options: { user_id: string; name: string }[]
}

const base = (patientId: string) => `/api/patients/${patientId}`

export function fetchPatientClinicians(patientId: string): Promise<PatientCliniciansResponse> {
  return get(`${base(patientId)}/clinicians`)
}

export function addCoTreating(
  patientId: string,
  userId: string,
): Promise<PatientCliniciansResponse> {
  return put(`${base(patientId)}/clinicians/${userId}`, { role: "co_treating" })
}

export function removeClinician(
  patientId: string,
  userId: string,
): Promise<PatientCliniciansResponse> {
  return del(`${base(patientId)}/clinicians/${userId}`)
}

export function transferPatient(
  patientId: string,
  toUserId: string,
  keepPreviousAsCoTreating: boolean,
): Promise<PatientCliniciansResponse> {
  return post(`${base(patientId)}/transfer`, {
    to_user_id: toUserId,
    keep_previous_as_co_treating: keepPreviousAsCoTreating,
  })
}
