// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  createInvite,
  listInvites,
  revokeInvite,
  type CreatePracticeInviteResponse,
  type NewPracticeInvite,
  type PracticeInvitesResponse,
} from "@/lib/api/practiceInvites"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

/** The practice's open invitations (owner or admin). */
export function usePracticeInvites(enabled: boolean) {
  return useAuthQuery<PracticeInvitesResponse>({
    queryKey: queryKeys.practiceInvites.all,
    queryFn: () => listInvites(),
    enabled,
  })
}

/** Invite an address into the practice, as a clinician or as staff with roles. */
export function useCreatePracticeInvite() {
  return useAuthMutation<CreatePracticeInviteResponse, NewPracticeInvite>({
    mutationFn: (invite) => createInvite(invite),
    invalidateKeys: [queryKeys.practiceInvites.all],
  })
}

/** Withdraw an open invitation. */
export function useRevokePracticeInvite() {
  return useAuthMutation<void, string>({
    mutationFn: (id) => revokeInvite(id),
    invalidateKeys: [queryKeys.practiceInvites.all],
  })
}
