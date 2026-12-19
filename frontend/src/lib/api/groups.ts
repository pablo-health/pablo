// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Groups API client
 *
 * `GET /api/groups/sessions?start&end`, `GET|POST /api/groups`, `GET|PATCH /api/groups/{id}`, `POST /api/groups/{id}/end`,
 * `POST /api/groups/{id}/members`, `DELETE /api/groups/{id}/members/{patient_id}`.
 * Every write answers with the whole group, roster and waitlist included.
 * Running one meeting (start, roll, end) lives under `/api/groups/{id}/sessions/{sid}`,
 * and its notes under `.../{sid}/notes`.
 * `GET /api/groups/clients/{patient_id}` is one client's groups, for their chart.
 */

import type {
  AttendanceStatus,
  ClientGroups,
  CreateGroupRequest,
  GroupDetail,
  GroupList,
  GroupSessions,
  UpdateGroupRequest,
} from "@/types/groups"
import type { NoteSignerFields } from "@/types/notes"
import { del, get, patch, post, put } from "./client"

const BASE = "/api/groups"

export function listGroups(): Promise<GroupList> {
  return get<GroupList>(BASE)
}

export function listGroupSessions(start: string, end: string): Promise<GroupSessions> {
  const params = new URLSearchParams({ start, end })
  return get<GroupSessions>(`${BASE}/sessions?${params}`)
}

export function getClientGroups(patientId: string): Promise<ClientGroups> {
  return get<ClientGroups>(`${BASE}/clients/${patientId}`)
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

// Running one group meeting. Leaders and admins only.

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

const base = (groupId: string, sessionId: string) => `${BASE}/${groupId}/sessions/${sessionId}`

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

// A meeting's notes, after it ends: the shared summary, each member's lines, signing them together.

export interface GroupSummaryNote {
  topics: string
  exercises: string
  plan: string
  status: "draft" | "signed"
  /** Members' names found in the summary; signing waits until there are none. */
  names_found: string[]
}

export interface MemberLines {
  participation: string
  response: string
  plan: string
}

export interface MemberNote extends MemberLines {
  patient_id: string
  name: string
  attendance: "present" | "late"
  note_id: string | null
  /** Other members' names found in this note. */
  names_found: string[]
  /** Names confirmed as someone else, not asked again. */
  different_person: string[]
  /** Not drafted: the leader writes this one and saves it as written. */
  left_for_leader: boolean
  signed: boolean
}

export interface GroupNotes {
  group_session_id: string
  /** With "summary_and_attendance", a member's lines are optional. */
  note_shape: "summary_and_member_note" | "summary_and_attendance"
  summary: GroupSummaryNote
  /** Members who came, by name. */
  members: MemberNote[]
}

const notesBase = (groupId: string, sessionId: string) => `${base(groupId, sessionId)}/notes`

export function fetchGroupNotes(groupId: string, sessionId: string): Promise<GroupNotes> {
  return get(notesBase(groupId, sessionId))
}

export function saveGroupSummary(
  groupId: string,
  sessionId: string,
  summary: Pick<GroupSummaryNote, "topics" | "exercises" | "plan">,
): Promise<GroupNotes> {
  return put(`${notesBase(groupId, sessionId)}/summary`, summary)
}

export function saveMemberLines(
  groupId: string,
  sessionId: string,
  patientId: string,
  lines: MemberLines & { as_written?: boolean },
): Promise<GroupNotes> {
  return put(`${notesBase(groupId, sessionId)}/members/${patientId}`, lines)
}

export function resolveMemberName(
  groupId: string,
  sessionId: string,
  patientId: string,
  name: string,
  resolution: "replace" | "different_person",
): Promise<GroupNotes> {
  return post(`${notesBase(groupId, sessionId)}/members/${patientId}/names`, { name, resolution })
}

export function signGroupNotes(
  groupId: string,
  sessionId: string,
  data: NoteSignerFields & { patient_ids: string[] },
): Promise<GroupNotes> {
  return post(`${notesBase(groupId, sessionId)}/sign`, data)
}
