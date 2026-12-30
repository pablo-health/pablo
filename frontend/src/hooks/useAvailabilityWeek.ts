// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { AvailabilityWeek, SaveWeekRequest } from "@/types/availability"
import {
  getAvailabilityWeek,
  listPracticeLocations,
  listWeekClinicians,
  saveAvailabilityWeek,
} from "@/lib/api/availabilityWeek"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

/** The caller's week, or a colleague's when `userId` is set. */
export function useAvailabilityWeek(userId: string | null = null) {
  return useAuthQuery({
    queryKey: queryKeys.availability.week(userId),
    queryFn: () => getAvailabilityWeek(userId),
  })
}

/** Only an owner or admin may ask, so the menu passes `enabled` from their status. */
export function useWeekClinicians(enabled: boolean) {
  return useAuthQuery({
    queryKey: queryKeys.availability.weekClinicians(),
    queryFn: () => listWeekClinicians(),
    staleTime: 60 * 1000,
    enabled,
  })
}

export function usePracticeLocations() {
  return useAuthQuery({
    queryKey: queryKeys.availability.offices(),
    queryFn: () => listPracticeLocations(),
    staleTime: 60 * 1000,
  })
}

/** Saving the week moves the calendar and the free times too, so every availability read refetches. */
export function useSaveAvailabilityWeek(userId: string | null = null) {
  return useAuthMutation<AvailabilityWeek, SaveWeekRequest>({
    mutationFn: (data) => saveAvailabilityWeek(data, userId),
    invalidateKeys: [queryKeys.availability.all],
  })
}
