// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type {
  AvailabilityRule,
  CheckConflictsRequest,
  CheckConflictsResponse,
  CreateAvailabilityRuleRequest,
  FreeSlotsResponse,
  ParseAvailabilityRulesRequest,
  ParseAvailabilityRulesResponse,
  UpdateAvailabilityRuleRequest,
} from "@/types/availability"
import {
  checkConflicts,
  createAvailabilityRule,
  deleteAvailabilityRule,
  getFreeSlots,
  listAvailabilityRules,
  parseAvailabilityRules,
  updateAvailabilityRule,
} from "@/lib/api/availability"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthQuery, useAuthMutation } from "./useAuthQuery"

/** The caller's rules, or only a colleague's time off when `userId` is set. */
export function useAvailabilityRules(token?: string, userId: string | null = null) {
  return useAuthQuery({
    queryKey: queryKeys.availability.rules(userId),
    queryFn: () => listAvailabilityRules(token, userId),
    staleTime: 60 * 1000,
  })
}

export function useCreateAvailabilityRule(token?: string, userId: string | null = null) {
  return useAuthMutation<AvailabilityRule, CreateAvailabilityRuleRequest>({
    mutationFn: (data) => createAvailabilityRule(data, token, userId),
    invalidateKeys: [queryKeys.availability.all],
  })
}

export function useUpdateAvailabilityRule(token?: string) {
  return useAuthMutation<
    AvailabilityRule,
    { ruleId: string; data: UpdateAvailabilityRuleRequest }
  >({
    mutationFn: ({ ruleId, data }) => updateAvailabilityRule(ruleId, data, token),
    invalidateKeys: [queryKeys.availability.all],
  })
}

export function useDeleteAvailabilityRule(token?: string, userId: string | null = null) {
  return useAuthMutation<void, string>({
    mutationFn: (ruleId) => deleteAvailabilityRule(ruleId, token, userId),
    invalidateKeys: [queryKeys.availability.all],
  })
}

export function useFreeSlots(date: string, duration?: number, token?: string) {
  return useAuthQuery<FreeSlotsResponse>({
    queryKey: queryKeys.availability.slots(date, duration),
    queryFn: () => getFreeSlots(date, duration, token),
    staleTime: 30 * 1000,
    enabled: !!date,
  })
}

export function useParseAvailabilityRules(token?: string) {
  return useAuthMutation<ParseAvailabilityRulesResponse, ParseAvailabilityRulesRequest>({
    mutationFn: (data) => parseAvailabilityRules(data, token),
  })
}

/**
 * Ask the rule engine about one proposed window, on demand.
 *
 * Deliberately a mutation rather than a query: the question is only worth
 * asking once the therapist has settled on a time and pressed save, not on
 * every keystroke in the date and time fields.
 */
export function useCheckConflicts(token?: string) {
  return useAuthMutation<CheckConflictsResponse, CheckConflictsRequest>({
    mutationFn: (data) => checkConflicts(data, token),
  })
}
