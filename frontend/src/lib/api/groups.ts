// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Groups API client
 *
 * `GET /api/groups/sessions?start&end`, `GET|POST /api/groups`, `GET|PATCH /api/groups/{id}`, `POST /api/groups/{id}/end`,
 * `POST /api/groups/{id}/members`, `DELETE /api/groups/{id}/members/{patient_id}`.
 * Every write answers with the whole group, roster and waitlist included.
 */

import type {
  CreateGroupRequest,
  GroupDetail,
  GroupList,
  GroupSessions,
  UpdateGroupRequest,
} from "@/types/groups"
import { del, get, patch, post } from "./client"

const BASE = "/api/groups"

export function listGroups(): Promise<GroupList> {
  return get<GroupList>(BASE)
}

export function listGroupSessions(start: string, end: string): Promise<GroupSessions> {
  const params = new URLSearchParams({ start, end })
  return get<GroupSessions>(`${BASE}/sessions?${params}`)
}

export function getGroup(groupId: string): Promise<GroupDetail> {
  return get<GroupDetail>(`${BASE}/${groupId}`)
}

export function createGroup(data: CreateGroupRequest): Promise<GroupDetail> {
  return post<GroupDetail>(BASE, data)
}

export function updateGroup(groupId: string, data: UpdateGroupRequest): Promise<GroupDetail> {
  return patch<GroupDetail>(`${BASE}/${groupId}`, data)
}

export function endGroup(groupId: string): Promise<GroupDetail> {
  return post<GroupDetail>(`${BASE}/${groupId}/end`, {})
}

export function addGroupMember(groupId: string, patientId: string): Promise<GroupDetail> {
  return post<GroupDetail>(`${BASE}/${groupId}/members`, { patient_id: patientId })
}

export function removeGroupMember(groupId: string, patientId: string): Promise<GroupDetail> {
  return del<GroupDetail>(`${BASE}/${groupId}/members/${patientId}`)
}
