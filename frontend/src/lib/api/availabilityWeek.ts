// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** A clinician's whole week of hours, read and saved in one piece, and the offices it names. */

import type {
  AvailabilityWeek,
  PracticeLocationList,
  SaveWeekRequest,
} from "@/types/availability"
import { get, put } from "./client"

export async function getAvailabilityWeek(token?: string): Promise<AvailabilityWeek> {
  return get<AvailabilityWeek>("/api/availability/week", token)
}

export async function saveAvailabilityWeek(
  data: SaveWeekRequest,
  token?: string
): Promise<AvailabilityWeek> {
  return put<AvailabilityWeek>("/api/availability/week", data, token)
}

/** Every office, closed ones too: a week may still name one. */
export async function listPracticeLocations(token?: string): Promise<PracticeLocationList> {
  return get<PracticeLocationList>("/api/practice/locations?include_archived=true", token)
}
