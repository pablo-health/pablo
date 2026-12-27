// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice members with their kind and per-practice roles.
 *
 * Any member may read the list. Changes are the owner's or an admin's; each
 * returns the whole list again. A kind change to staff is refused with 409
 * `HOLDS_CLIENTS` while the member still holds clients or future visits.
 */

import { del, get, put } from "./client"

export type MemberKind = "clinician" | "staff"

export interface PracticeRoleOption {
  key: string
  label: string
}

export interface PracticeMember {
  user_id: string
  name: string | null
  email: string
  kind: MemberKind
  roles: string[]
  /** True for the owner too. */
  is_admin: boolean
  is_owner: boolean
}

export interface PracticeMembersResponse {
  members: PracticeMember[]
  /** Every role this deployment grants. */
  roles: PracticeRoleOption[]
}

const BASE = "/api/practice/roles"

export async function listPracticeMembers(token?: string): Promise<PracticeMembersResponse> {
  return get<PracticeMembersResponse>(BASE, token)
}

export async function setMemberRole(
  userId: string,
  role: string,
  held: boolean,
  token?: string,
): Promise<PracticeMembersResponse> {
  const path = `${BASE}/${encodeURIComponent(userId)}/${encodeURIComponent(role)}`
  return held ? put<PracticeMembersResponse>(path, {}, token) : del<PracticeMembersResponse>(path, token)
}

export async function setMemberKind(
  userId: string,
  kind: MemberKind,
  token?: string,
): Promise<PracticeMembersResponse> {
  return put<PracticeMembersResponse>(`${BASE}/${encodeURIComponent(userId)}/kind`, { kind }, token)
}
