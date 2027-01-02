// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The practice's services, for its owner and admins: who offers each, and one
 * edit written to every clinician who offers it. A service is named by its
 * name and length. See backend/app/routes/practice_services.py.
 */

import type {
  CreateAppointmentTypeRequest,
  PracticeService,
  PracticeServicesResponse,
  UpdateAppointmentTypeRequest,
  WhenDay,
} from "@/types/scheduling"
import { del, get, patch, post, put } from "./client"

const ENDPOINT = "/api/practice/services"

/** The query that names one service. */
export interface ServiceKey {
  name: string
  minutes: number
}

function query({ name, minutes }: ServiceKey, extra: Record<string, string> = {}): string {
  return new URLSearchParams({ name, minutes: String(minutes), ...extra }).toString()
}

export function listPracticeServices(): Promise<PracticeServicesResponse> {
  return get<PracticeServicesResponse>(ENDPOINT)
}

export function createPracticeService(
  data: CreateAppointmentTypeRequest & { user_ids: string[] }
): Promise<PracticeService> {
  return post<PracticeService>(ENDPOINT, data)
}

/** 409 `FEE_VARIES` when the copies' fees or codes differ, until sent with `confirm`. */
export function updatePracticeService(
  key: ServiceKey,
  data: UpdateAppointmentTypeRequest & { confirm?: boolean }
): Promise<PracticeService> {
  return patch<PracticeService>(`${ENDPOINT}?${query(key)}`, data)
}

/** 409 `UPCOMING_APPOINTMENTS` with the count, until sent with `upcoming: "keep"`. */
export function setPracticeServiceClinicians(
  key: ServiceKey,
  userIds: string[],
  upcoming?: "keep"
): Promise<PracticeService> {
  return put<PracticeService>(`${ENDPOINT}/clinicians?${query(key)}`, { user_ids: userIds, upcoming })
}

export function setPracticeServiceWhen(key: ServiceKey, days: WhenDay[]): Promise<PracticeService> {
  return put<PracticeService>(`${ENDPOINT}/when?${query(key)}`, { days })
}

export function deletePracticeService(key: ServiceKey, upcoming?: "keep"): Promise<void> {
  return del<void>(`${ENDPOINT}?${query(key, upcoming ? { upcoming } : {})}`)
}
