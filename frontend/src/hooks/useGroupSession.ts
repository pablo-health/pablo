// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  endGroupSession,
  fetchGroupSession,
  markAttendance,
  markEveryoneHere,
  startGroupSession,
  type AttendanceStatus,
  type GroupSessionRun,
} from "@/lib/api/groups"
import { queryKeys } from "@/lib/api/queryKeys"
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

/** Every change answers with the whole meeting, which replaces the cached one. */
export function useChangeGroupSession(groupId: string, sessionId: string) {
  return useAuthMutation<GroupSessionRun, SessionChange>({
    mutationFn: (change) => {
      if (change.kind === "start") return startGroupSession(groupId, sessionId)
      if (change.kind === "mark")
        return markAttendance(groupId, sessionId, change.patientId, change.status)
      if (change.kind === "everyone-here") return markEveryoneHere(groupId, sessionId)
      return endGroupSession(groupId, sessionId)
    },
    onSuccess: (data, _change, client) =>
      client.setQueryData(queryKeys.groupSession(groupId, sessionId), data),
  })
}
