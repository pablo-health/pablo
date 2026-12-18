// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** The groups API's requests and responses (`backend/app/models/groups.py`). */

export type GroupKind = "therapy" | "education" | "skills"
export type GroupPlace = "in_person" | "video"
export type AttendanceStatus = "present" | "late" | "absent" | "excused"

export interface GroupLeader {
  user_id: string
  name: string | null
  role: string
}

export interface Group {
  id: string
  name: string
  kind: GroupKind
  note_shape: string
  status: "active" | "ended"
  capacity: number
  fee_cents: number
  place: GroupPlace
  room: string | null
  video_link: string | null
  /** 0 is Monday. */
  weekday: number
  /** "HH:MM:SS" on the group's own calendar. */
  start_time: string
  /** The zone `weekday` and `start_time` are kept in, e.g. "America/New_York". */
  time_zone: string
  duration_minutes: number
  starts_on: string
  ends_on: string | null
  leaders: GroupLeader[]
  active_count: number
  waitlist_count: number
}

export interface AttendanceMark {
  start_at: string
  status: AttendanceStatus
}

export interface RosterMember {
  patient_id: string
  name: string
  joined_at: string
  /** The last 8 marks, oldest first. */
  recent: AttendanceMark[]
}

export interface WaitingMember {
  patient_id: string
  name: string
  position: number
}

export interface GroupSession {
  id: string
  group_id: string
  start_at: string
  end_at: string
  status: string
}

export type GroupSessionStatus = "scheduled" | "in_progress" | "ended" | "cancelled"

/** One meeting as the calendar and Today show it. */
export interface CalendarGroupSession extends GroupSession {
  status: GroupSessionStatus
  group_name: string
  place: GroupPlace
  room: string | null
  /** Members marked present or late. */
  present_count: number
  active_count: number
}

export interface GroupSessions {
  sessions: CalendarGroupSession[]
}

/** A client who left while notes from meetings they came to were still unsigned. */
export interface LeftMember {
  patient_id: string
  name: string
  meetings: number
}

export interface GroupDetail extends Group {
  roster: RosterMember[]
  waitlist: WaitingMember[]
  /** Leaders keep the group's access to these clients until the notes are signed. */
  notes_to_sign: LeftMember[]
  past_sessions: GroupSession[]
}

export interface GroupList {
  groups: Group[]
}

export interface GroupFields {
  name: string
  kind: GroupKind
  weekday: number
  start_time: string
  duration_minutes: number
  place: GroupPlace
  capacity: number
  fee_cents: number
  room: string | null
  video_link: string | null
}

export type CreateGroupRequest = GroupFields
export type UpdateGroupRequest = Partial<GroupFields>

/** One group on a client's chart (`GET /api/groups/clients/{patient_id}`): no roster, no other member. */
export interface ClientGroup {
  group_id: string
  name: string
  group_status: "active" | "ended"
  membership: "active" | "waitlisted"
  joined_at: string
  /** The client's last 8 marks, oldest first. */
  recent: AttendanceMark[]
}

export interface ClientGroups {
  groups: ClientGroup[]
}
