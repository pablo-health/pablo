// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Availability Rules API Functions
 *
 * Type-safe wrappers for the therapist availability-rule endpoints.
 */

import type {
  AvailabilityRule,
  AvailabilityRuleListResponse,
  CheckConflictsRequest,
  CheckConflictsResponse,
  CreateAvailabilityRuleRequest,
  FloatingBlockException,
  FloatingBlocksResponse,
  FreeSlotsResponse,
  ParseAvailabilityRulesRequest,
  ParseAvailabilityRulesResponse,
  UpdateAvailabilityRuleRequest,
} from "@/types/availability"
import { del, get, patch, post, put } from "./client"

/** `?user_id=` for a colleague: an owner or admin sees and changes only their time off. */
export function forColleague(path: string, userId?: string | null): string {
  return userId ? `${path}?user_id=${encodeURIComponent(userId)}` : path
}

export async function listAvailabilityRules(
  token?: string,
  userId?: string | null
): Promise<AvailabilityRuleListResponse> {
  return get<AvailabilityRuleListResponse>(forColleague("/api/availability/rules", userId), token)
}

export async function createAvailabilityRule(
  data: CreateAvailabilityRuleRequest,
  token?: string,
  userId?: string | null
): Promise<AvailabilityRule> {
  return post<AvailabilityRule>(forColleague("/api/availability/rules", userId), data, token)
}

export async function updateAvailabilityRule(
  ruleId: string,
  data: UpdateAvailabilityRuleRequest,
  token?: string
): Promise<AvailabilityRule> {
  return patch<AvailabilityRule>(`/api/availability/rules/${ruleId}`, data, token)
}

export async function deleteAvailabilityRule(
  ruleId: string,
  token?: string,
  userId?: string | null
): Promise<void> {
  return del<void>(forColleague(`/api/availability/rules/${ruleId}`, userId), token)
}

export async function getFreeSlots(
  date: string,
  duration?: number,
  token?: string
): Promise<FreeSlotsResponse> {
  const params = new URLSearchParams({ date })
  if (duration) params.set("duration", String(duration))
  return get<FreeSlotsResponse>(`/api/availability/slots?${params}`, token)
}

export async function parseAvailabilityRules(
  data: ParseAvailabilityRulesRequest,
  token?: string
): Promise<ParseAvailabilityRulesResponse> {
  return post<ParseAvailabilityRulesResponse>("/api/availability/rules/parse", data, token)
}

/**
 * Check a proposed booking window against the clinician's availability
 * rules. The authoritative answer is the one the write path gives, so this
 * is asked once at save time rather than as the therapist types.
 */
export async function checkConflicts(
  data: CheckConflictsRequest,
  token?: string
): Promise<CheckConflictsResponse> {
  return post<CheckConflictsResponse>("/api/availability/check", data, token)
}

/** Where each floating block sits on one date ("YYYY-MM-DD", practice-local). */
export async function getFloatingBlocks(
  date: string,
  token?: string
): Promise<FloatingBlocksResponse> {
  const params = new URLSearchParams({ date })
  return get<FloatingBlocksResponse>(`/api/availability/floating-blocks?${params}`, token)
}

/** Pin a floating block to a start on one date, or skip it that date. */
export async function setFloatingBlockException(
  ruleId: string,
  date: string,
  exception: FloatingBlockException,
  token?: string
): Promise<AvailabilityRule> {
  return put<AvailabilityRule>(
    `/api/availability/rules/${ruleId}/exceptions/${date}`,
    exception,
    token
  )
}

/** Let a floating block float again on one date. */
export async function clearFloatingBlockException(
  ruleId: string,
  date: string,
  token?: string
): Promise<AvailabilityRule> {
  return del<AvailabilityRule>(`/api/availability/rules/${ruleId}/exceptions/${date}`, token)
}
