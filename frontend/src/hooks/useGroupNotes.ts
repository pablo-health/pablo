// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  fetchGroupNotes,
  resolveMemberName,
  saveGroupSummary,
  saveMemberLines,
  signGroupNotes,
  type GroupNotes,
  type GroupSummaryNote,
  type MemberLines,
} from "@/lib/api/groups"
import { queryKeys } from "@/lib/api/queryKeys"
import type { NoteSignerFields } from "@/types/notes"
import { withDashboard } from "./dashboardFreshness"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

export function useGroupNotes(groupId: string, sessionId: string) {
  return useAuthQuery<GroupNotes>({
    queryKey: queryKeys.groupNotes(groupId, sessionId),
    queryFn: () => fetchGroupNotes(groupId, sessionId),
  })
}

export type NotesChange =
  | { kind: "summary"; summary: Pick<GroupSummaryNote, "topics" | "exercises" | "plan"> }
  | { kind: "member"; patientId: string; lines: MemberLines; asWritten?: boolean }
  | { kind: "name"; patientId: string; name: string; resolution: "replace" | "different_person" }
  | { kind: "sign"; patientIds: string[]; signer: NoteSignerFields }

function send(groupId: string, sessionId: string, change: NotesChange): Promise<GroupNotes> {
  switch (change.kind) {
    case "summary":
      return saveGroupSummary(groupId, sessionId, change.summary)
    case "member":
      return saveMemberLines(groupId, sessionId, change.patientId, {
        ...change.lines,
        ...(change.asWritten && { as_written: true }),
      })
    case "name":
      return resolveMemberName(groupId, sessionId, change.patientId, change.name, change.resolution)
    case "sign":
      return signGroupNotes(groupId, sessionId, { ...change.signer, patient_ids: change.patientIds })
  }
}

/**
 * Every change answers with all the notes, which replace the cached ones; a
 * failure shows as the app's toast. Signing also refreshes the notes lists.
 */
export function useChangeGroupNotes(groupId: string, sessionId: string) {
  return useAuthMutation<GroupNotes, NotesChange>({
    mutationFn: (change) => send(groupId, sessionId, change),
    onSuccess: (data, _change, client) =>
      client.setQueryData(queryKeys.groupNotes(groupId, sessionId), data),
    invalidateKeys: (change) =>
      change.kind === "sign" ? withDashboard([queryKeys.notes.all, queryKeys.sessions.lists()]) : [],
  })
}
