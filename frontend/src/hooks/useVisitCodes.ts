// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { getVisitCodes, setVisitCodes } from "@/lib/api/visitCodes"
import { queryKeys } from "@/lib/api/queryKeys"
import type { SetVisitCodesRequest, VisitCodes } from "@/types/visitCodes"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

/** Under the appointment's key, so any appointment write (a code edit too) reads it again. */
const codesKey = (appointmentId: string) =>
  [...queryKeys.appointments.detail(appointmentId), "billing-codes"] as const

export function useVisitCodes(appointmentId: string) {
  return useAuthQuery<VisitCodes>({
    queryKey: codesKey(appointmentId),
    queryFn: () => getVisitCodes(appointmentId),
  })
}

/** Setting the codes changes the visit's service code too, so appointments are read again. */
export function useSetVisitCodes(appointmentId: string) {
  return useAuthMutation<VisitCodes, SetVisitCodesRequest>({
    mutationFn: (data) => setVisitCodes(appointmentId, data),
    invalidateKeys: [queryKeys.appointments.all],
  })
}
