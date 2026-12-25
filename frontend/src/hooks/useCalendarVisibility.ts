// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  fetchCalendarVisibility,
  setCalendarVisibility,
  type CalendarVisibilityLevel,
  type CalendarVisibilityResponse,
} from "@/lib/api/calendarVisibility"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

/** Every clinician's level (owner and admins only; a 403 for anyone else). */
export function useCalendarVisibility() {
  return useAuthQuery<CalendarVisibilityResponse>({
    queryKey: queryKeys.calendarVisibility.all,
    queryFn: () => fetchCalendarVisibility(),
  })
}

export function useSetCalendarVisibility() {
  return useAuthMutation<
    CalendarVisibilityResponse,
    { userId: string; level: CalendarVisibilityLevel }
  >({
    mutationFn: ({ userId, level }) => setCalendarVisibility(userId, level),
    invalidateKeys: [queryKeys.calendarVisibility.all, queryKeys.practiceCalendar.all],
  })
}
