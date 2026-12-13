// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { ApiError } from "@/lib/api/client"
import {
  ATTENDANCE_INCOMPLETE,
  endGroupSession,
  fetchGroupSession,
  markAttendance,
  markEveryoneHere,
  startGroupSession,
  type GroupSessionRun,
} from "@/lib/api/groups"
import { queryKeys } from "@/lib/api/queryKeys"
import type { AttendanceStatus } from "@/types/groups"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

export function useGroupSession(groupId: string, sessionId: string) {
  return useAuthQuery<GroupSessionRun>({
    queryKey: queryKeys.groupSession(groupId, sessionId),
    queryFn: () => fetchGroupSession(groupId, sessionId),
  })
}

export type SessionChange =
  | { kind: "start" }
  | { kind: "mark"; patientId: string; status: AttendanceStatus }
  | { kind: "everyone-here" }
  | { kind: "end" }

function send(groupId: string, sessionId: string, change: SessionChange) {
  if (change.kind === "start") return startGroupSession(groupId, sessionId)
  if (change.kind === "mark") return markAttendance(groupId, sessionId, change.patientId, change.status)
  if (change.kind === "everyone-here") return markEveryoneHere(groupId, sessionId)
  return endGroupSession(groupId, sessionId)
}

/**
 * Every change answers with the whole meeting, which replaces the cached one.
 * A failure shows as the app's toast, except a refused End: the screen asks for the marks itself.
 */
export function useChangeGroupSession(groupId: string, sessionId: string) {
  return useAuthMutation<GroupSessionRun, SessionChange>({
    mutationFn: async (change) => {
      try {
        return await send(groupId, sessionId, change)
      } catch (error) {
        if (error instanceof ApiError && error.code === ATTENDANCE_INCOMPLETE) {
          error.handledExternally = true
        }
        throw error
      }
    },
    onSuccess: (data, _change, client) =>
      client.setQueryData(queryKeys.groupSession(groupId, sessionId), data),
  })
}
