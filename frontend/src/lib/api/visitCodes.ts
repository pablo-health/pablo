// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { SetVisitCodesRequest, VisitCodes } from "@/types/visitCodes"
import { get, put } from "./client"

const url = (appointmentId: string) => `/api/appointments/${appointmentId}/billing-codes`

export async function getVisitCodes(appointmentId: string): Promise<VisitCodes> {
  return get<VisitCodes>(url(appointmentId))
}

export async function setVisitCodes(
  appointmentId: string,
  data: SetVisitCodesRequest,
): Promise<VisitCodes> {
  return put<VisitCodes>(url(appointmentId), data)
}
