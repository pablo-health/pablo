// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  addCoTreating,
  fetchPatientClinicians,
  removeClinician,
  transferPatient,
  type PatientCliniciansResponse,
} from "@/lib/api/patientClinicians"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

export function usePatientClinicians(patientId: string) {
  return useAuthQuery<PatientCliniciansResponse>({
    queryKey: queryKeys.patientClinicians(patientId),
    queryFn: () => fetchPatientClinicians(patientId),
  })
}

export type ClinicianChange =
  | { kind: "add"; userId: string }
  | { kind: "remove"; userId: string }
  | { kind: "transfer"; userId: string; keepPrevious: boolean }

/** Add, remove or transfer; the chart itself is refetched, since a transfer can end the caller's access. */
export function useChangePatientClinicians(patientId: string) {
  return useAuthMutation<PatientCliniciansResponse, ClinicianChange>({
    mutationFn: (change) => {
      if (change.kind === "add") return addCoTreating(patientId, change.userId)
      if (change.kind === "remove") return removeClinician(patientId, change.userId)
      return transferPatient(patientId, change.userId, change.keepPrevious)
    },
    invalidateKeys: [
      queryKeys.patientClinicians(patientId),
      queryKeys.patients.detail(patientId),
    ],
  })
}
