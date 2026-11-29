// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice invites API client, for the practice owner or an admin.
 *
 * The link is emailed and never returned, so nothing here carries a token.
 */

import { del, get, post } from "./client"

export interface PracticeInvite {
  id: string
  email: string
  invited_by: string | null
  created_at: string
  expires_at: string
}

export interface CreatePracticeInviteResponse extends PracticeInvite {
  /** False when the invitation was saved but the email did not go. */
  email_sent: boolean
}

export interface PracticeInvitesResponse {
  invites: PracticeInvite[]
}

export async function listInvites(token?: string): Promise<PracticeInvitesResponse> {
  return get<PracticeInvitesResponse>("/api/practice/invites", token)
}

export async function createInvite(
  email: string,
  token?: string,
): Promise<CreatePracticeInviteResponse> {
  return post<CreatePracticeInviteResponse>("/api/practice/invites", { email }, token)
}

export async function revokeInvite(id: string, token?: string): Promise<void> {
  return del<void>(`/api/practice/invites/${encodeURIComponent(id)}`, token)
}
