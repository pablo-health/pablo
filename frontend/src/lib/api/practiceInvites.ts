// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice invites API client, for the practice owner or an admin.
 *
 * The link is emailed and never returned, so nothing here carries a token.
 */

import { del, get, post } from "./client"
import type { MemberKind } from "./practiceRoles"

export interface PracticeInvite {
  id: string
  email: string
  kind: MemberKind
  /** Roles the member gets on joining. */
  roles: string[]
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

export interface NewPracticeInvite {
  email: string
  kind: MemberKind
  roles: string[]
}

export async function createInvite(
  invite: NewPracticeInvite,
  token?: string,
): Promise<CreatePracticeInviteResponse> {
  return post<CreatePracticeInviteResponse>("/api/practice/invites", invite, token)
}

export async function revokeInvite(id: string, token?: string): Promise<void> {
  return del<void>(`/api/practice/invites/${encodeURIComponent(id)}`, token)
}
