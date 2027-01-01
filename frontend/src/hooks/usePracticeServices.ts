// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { ApiError } from "@/lib/api/client"
import { listPracticeServices } from "@/lib/api/practiceServices"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

/** Every service in the practice, with who offers it. Owner or admin only, so `enabled` says whether to ask. */
export function usePracticeServices(enabled: boolean) {
  return useAuthQuery({
    queryKey: queryKeys.appointmentTypes.practice(),
    queryFn: listPracticeServices,
    staleTime: 60 * 1000,
    enabled,
  })
}

/**
 * Sends one write from `lib/api/practiceServices`, then rereads every clinician's
 * services and weeks. A 409 is the screen's to explain, so it is not toasted too.
 */
export function usePracticeServiceWrite() {
  return useAuthMutation({
    mutationFn: async (send: () => Promise<unknown>) => {
      try {
        return await send()
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) err.handledExternally = true
        throw err
      }
    },
    invalidateKeys: [queryKeys.appointmentTypes.all, queryKeys.availability.all],
  })
}
