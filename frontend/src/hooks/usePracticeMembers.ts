// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  fetchLeaverClients,
  removePracticeMember,
  type LeaverClientsResponse,
  type RemovePracticeMemberRequest,
} from "@/lib/api/practiceMembers"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

/** The clients a clinician is primary for, and who may take them; null fetches nothing. */
export function useLeaverClients(userId: string | null) {
  return useAuthQuery<LeaverClientsResponse>({
    queryKey: queryKeys.practiceMembers.clients(userId ?? ""),
    queryFn: () => fetchLeaverClients(userId ?? ""),
    enabled: userId !== null,
  })
}

/** Hand a clinician's clients over and remove them from the practice. */
export function useRemovePracticeMember() {
  return useAuthMutation<
    { clients_handed_over: number },
    { userId: string; body: RemovePracticeMemberRequest }
  >({
    mutationFn: ({ userId, body }) => removePracticeMember(userId, body),
    invalidateKeys: [queryKeys.practiceAdmins.all, queryKeys.practiceMembers.all, queryKeys.patients.all],
  })
}
