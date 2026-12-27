// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Removing a clinician from the practice. For the practice owner and its
 * admins; only the owner removes an admin.
 *
 * `GET /api/practice/members/{user_id}/clients` — whom they are primary for,
 * the groups they lead alone, and who may take them over,
 * `POST /api/practice/members/{user_id}/remove` — hand them over and remove.
 * `/api/practice/members/removed-appointments` — the upcoming appointments of
 * clinicians who have left, each reassigned, rescheduled or cancelled.
 */

import { get, patch, post } from "./client"

export interface LeaverClient {
  patient_id: string
  first_name: string
  last_name: string
}

export interface ClientReceiver {
  user_id: string
  name: string
}

/** An active group nobody else leads, so it needs a new leader. */
export interface LeaverGroup {
  group_id: string
  name: string
}

export interface LeaverClientsResponse {
  clients: LeaverClient[]
  groups: LeaverGroup[]
  receivers: ClientReceiver[]
  /** Their upcoming appointments, which stay on the calendar after removal. */
  upcoming_appointments: number
}

export interface RemovePracticeMemberRequest {
  /** Takes every client not in `overrides`. */
  default_receiver_id: string | null
  /** patient_id -> the clinician who takes that client instead. */
  overrides: Record<string, string>
  /** group_id -> its new leader, for every group in `groups`. */
  group_leaders: Record<string, string>
}

export async function fetchLeaverClients(
  userId: string,
  token?: string,
): Promise<LeaverClientsResponse> {
  return get<LeaverClientsResponse>(`/api/practice/members/${userId}/clients`, token)
}

export async function removePracticeMember(
  userId: string,
  body: RemovePracticeMemberRequest,
  token?: string,
): Promise<{ clients_handed_over: number }> {
  return post(`/api/practice/members/${userId}/remove`, body, token)
}

/** An upcoming appointment whose clinician has left the practice. */
export interface RemovedAppointment {
  id: string
  start_at: string
  end_at: string
  status: string
  clinician_id: string
  clinician_name: string
  appointment_type: string | null
  recurring: boolean
  /** Null when no clinician of the practice sees the client: it can only be cancelled. */
  client_name: string | null
  primary_clinician_id: string | null
  /** Who may take it over: clinicians who see the client. */
  clinician_options: string[]
}

export interface RemovedAppointmentsResponse {
  appointments: RemovedAppointment[]
  clinicians: ClientReceiver[]
}

export interface RemovedAppointmentChange {
  appointment_id: string
  status: string
}

const REMOVED = "/api/practice/members/removed-appointments"

export async function fetchRemovedAppointments(token?: string): Promise<RemovedAppointmentsResponse> {
  return get<RemovedAppointmentsResponse>(REMOVED, token)
}

export async function reassignRemovedAppointment(
  appointmentId: string,
  clinicianId: string,
  token?: string,
): Promise<RemovedAppointmentChange> {
  return post(`${REMOVED}/${appointmentId}/reassign`, { clinician_id: clinicianId }, token)
}

export async function rescheduleRemovedAppointment(
  appointmentId: string,
  startAt: string,
  token?: string,
): Promise<RemovedAppointmentChange> {
  return patch(`${REMOVED}/${appointmentId}`, { start_at: startAt }, token)
}

export async function cancelRemovedAppointment(
  appointmentId: string,
  token?: string,
): Promise<RemovedAppointmentChange> {
  return post(`${REMOVED}/${appointmentId}/cancel`, {}, token)
}
