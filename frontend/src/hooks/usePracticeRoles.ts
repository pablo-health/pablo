// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  listPracticeMembers,
  setMemberKind,
  setMemberRole,
  type MemberKind,
  type PracticeMembersResponse,
} from "@/lib/api/practiceRoles"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

/** Every member of the practice with kind, roles and admin flag. */
export function usePracticeRoles() {
  return useAuthQuery<PracticeMembersResponse>({
    queryKey: queryKeys.practiceRoles.all,
    queryFn: () => listPracticeMembers(),
  })
}

/** Grant or take away one role. */
export function useSetMemberRole() {
  return useAuthMutation<PracticeMembersResponse, { userId: string; role: string; held: boolean }>({
    mutationFn: ({ userId, role, held }) => setMemberRole(userId, role, held),
    onSuccess: (data, _vars, client) => client.setQueryData(queryKeys.practiceRoles.all, data),
  })
}

/** Make a member staff or a clinician. */
export function useSetMemberKind() {
  return useAuthMutation<PracticeMembersResponse, { userId: string; kind: MemberKind }>({
    mutationFn: ({ userId, kind }) => setMemberKind(userId, kind),
    onSuccess: (data, _vars, client) => client.setQueryData(queryKeys.practiceRoles.all, data),
  })
}
