// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Removing a clinician from the practice. For the practice owner and its
 * admins; only the owner removes an admin.
 *
 * `GET /api/practice/members/{user_id}/clients` — whom they are primary for,
 * the groups they lead alone, and who may take them over,
 * `POST /api/practice/members/{user_id}/remove` — hand them over and remove.
 */

import { get, post } from "./client"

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
