// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A clinician's whole week of hours, read and saved in one piece, and the
 * offices it names. `userId` names a colleague's week (owner or admin only).
 */

import type {
  AvailabilityWeek,
  PracticeLocationList,
  SaveWeekRequest,
  WeekClinicianList,
} from "@/types/availability"
import { get, put } from "./client"

function weekPath(userId?: string | null): string {
  return userId ? `/api/availability/week?user_id=${encodeURIComponent(userId)}` : "/api/availability/week"
}

export async function getAvailabilityWeek(userId?: string | null): Promise<AvailabilityWeek> {
  return get<AvailabilityWeek>(weekPath(userId))
}

export async function saveAvailabilityWeek(
  data: SaveWeekRequest,
  userId?: string | null
): Promise<AvailabilityWeek> {
  return put<AvailabilityWeek>(weekPath(userId), data)
}

/** Whose week an owner or admin may open: themselves first, then by name. */
export async function listWeekClinicians(): Promise<WeekClinicianList> {
  return get<WeekClinicianList>("/api/availability/week/clinicians")
}

/** Every office, closed ones too: a week may still name one. */
export async function listPracticeLocations(token?: string): Promise<PracticeLocationList> {
  return get<PracticeLocationList>("/api/practice/locations?include_archived=true", token)
}
