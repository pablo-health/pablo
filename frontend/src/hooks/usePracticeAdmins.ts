// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  grantPracticeAdmin,
  revokePracticeAdmin,
  type PracticeAdminsResponse,
} from "@/lib/api/practiceAdmins"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation } from "./useAuthQuery"

interface SetPracticeAdminVariables {
  userId: string
  isAdmin: boolean
}

/** Make a member an admin, or stop them being one. */
export function useSetPracticeAdmin() {
  return useAuthMutation<PracticeAdminsResponse, SetPracticeAdminVariables>({
    mutationFn: ({ userId, isAdmin }) =>
      isAdmin ? grantPracticeAdmin(userId) : revokePracticeAdmin(userId),
    invalidateKeys: [queryKeys.practiceRoles.all],
  })
}
