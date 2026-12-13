// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Running one group meeting: start it, take the roll, end it. Leaders and admins only. */

import { post, put, get } from "./client"

export type AttendanceStatus = "present" | "late" | "absent" | "excused"

export interface SessionMember {
  patient_id: string
  name: string
  /** Null until marked. */
  status: AttendanceStatus | null
  arrived_at: string | null
  /** "portal" when the client excused themselves. */
  excused_source: string | null
}

export interface GroupSessionRun {
  id: string
  group_id: string
  group_name: string
  start_at: string
  end_at: string
  status: "scheduled" | "in_progress" | "ended" | "cancelled"
  members: SessionMember[]
}

/** The code and `details.unmarked` of the 409 an End gets while anyone is unmarked. */
export const ATTENDANCE_INCOMPLETE = "ATTENDANCE_INCOMPLETE"

const base = (groupId: string, sessionId: string) => `/api/groups/${groupId}/sessions/${sessionId}`

export function fetchGroupSession(groupId: string, sessionId: string): Promise<GroupSessionRun> {
  return get(base(groupId, sessionId))
}

export function startGroupSession(groupId: string, sessionId: string): Promise<GroupSessionRun> {
  return post(`${base(groupId, sessionId)}/start`, {})
}

export function markAttendance(
  groupId: string,
  sessionId: string,
  patientId: string,
  status: AttendanceStatus,
): Promise<GroupSessionRun> {
  return put(`${base(groupId, sessionId)}/attendance/${patientId}`, { status })
}

export function markEveryoneHere(groupId: string, sessionId: string): Promise<GroupSessionRun> {
  return post(`${base(groupId, sessionId)}/everyone-here`, {})
}

export function endGroupSession(groupId: string, sessionId: string): Promise<GroupSessionRun> {
  return post(`${base(groupId, sessionId)}/end`, {})
}
