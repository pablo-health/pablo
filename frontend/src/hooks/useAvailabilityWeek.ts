// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { AvailabilityWeek, SaveWeekRequest } from "@/types/availability"
import {
  getAvailabilityWeek,
  listPracticeLocations,
  saveAvailabilityWeek,
} from "@/lib/api/availabilityWeek"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

export function useAvailabilityWeek() {
  return useAuthQuery({
    queryKey: queryKeys.availability.week(),
    queryFn: () => getAvailabilityWeek(),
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
export function useSaveAvailabilityWeek() {
  return useAuthMutation<AvailabilityWeek, SaveWeekRequest>({
    mutationFn: (data) => saveAvailabilityWeek(data),
    invalidateKeys: [queryKeys.availability.all],
  })
}
