// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * One form, walked a question at a time, against the portal's routes.
 *
 * The walk itself is `PacketWalk`; this is what feeds it: the assignment
 * read, the save on Continue and the send.
 *
 * A stepped walk rather than one long page. Most people meet this on a
 * phone, and sixteen measure items plus a free-text box on a single scroll
 * is the shape that gets abandoned halfway.
 *
 * **Where it resumes is the server's answer.** `progress.missing` holds item
 * ids in the order the form asks them, so "continue" means the first id it
 * names — not the furthest screen this browser remembers, which would send
 * somebody back to a question they answered on another device. On a form
 * sent back, it is the first correction still to do.
 *
 * **No autosave** is a deliberate choice rather than a missing feature:
 * fewer writes of a person's clinical answers, and a state the patient can
 * see.
 */

"use client"

import { useCallback, useEffect } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  fetchAssignment,
  PatientIntakeError,
  saveAnswer,
  submitAssignment,
  type IntakeAssignmentItem,
  type IntakeForm,
} from "@/lib/api/patientIntake"
import type { VisibilityMap } from "@/lib/intake/visibility"
import { FormsLoadFailed, FormsLoading } from "./FormsNotice"
import { PacketWalk } from "./PacketWalk"
import type { AnswerValue } from "./renderers/types"

export { measureSize } from "./PacketWalk"

export const assignmentKey = (token: string, id: string) =>
  ["patient-intake", "assignment", token, id] as const

export interface PacketFlowProps {
  sessionToken: string
  assignmentId: string
  form: IntakeForm | null
  /** Raised when a request comes back 401 or 403: the shell owns both. */
  onSessionLost: () => void
  /** Called after any write, so the list behind this can refetch. */
  onChanged: () => void
  onClose: () => void
  /** The visibility seam, so a test can pin the walk against an answer. */
  visibility?: VisibilityMap
}

export function PacketFlow({
  sessionToken,
  assignmentId,
  form,
  onSessionLost,
  onChanged,
  onClose,
  visibility,
}: PacketFlowProps) {
  const queryClient = useQueryClient()

  const assignment = useQuery({
    queryKey: assignmentKey(sessionToken, assignmentId),
    queryFn: () => fetchAssignment(sessionToken, assignmentId),
    retry: false,
  })

  // Re-read rather than patched in place: what comes back carries the
  // server's answer about progress, and no client may work that out itself.
  const reread = useCallback(() => {
    onChanged()
    void queryClient.invalidateQueries({ queryKey: assignmentKey(sessionToken, assignmentId) })
  }, [onChanged, queryClient, sessionToken, assignmentId])

  const save = useMutation({
    mutationFn: ({ item, value }: { item: IntakeAssignmentItem; value: AnswerValue }) =>
      saveAnswer(sessionToken, assignmentId, item.id, value),
    onSuccess: onChanged,
  })

  const submit = useMutation({
    mutationFn: () => submitAssignment(sessionToken, assignmentId),
    onSuccess: reread,
  })

  // A session that died under an open form is the shell's to answer, and
  // saying so is a state change — so it happens after the render, not in it.
  const loadError = assignment.error
  useEffect(() => {
    if (loadError instanceof PatientIntakeError && loadError.kind === "expired") onSessionLost()
  }, [loadError, onSessionLost])

  if (assignment.isError) {
    return <FormsLoadFailed onRetry={() => void assignment.refetch()} />
  }
  if (assignment.isPending) return <FormsLoading />

  const detail = assignment.data
  return (
    <PacketWalk
      items={detail.items}
      artifacts={detail.artifacts}
      correction={detail.correction}
      outstanding={detail.correction?.outstanding ?? detail.progress.missing}
      form={form}
      assignmentId={assignmentId}
      sessionToken={sessionToken}
      onSessionLost={onSessionLost}
      onClose={onClose}
      onWrote={reread}
      save={(item, value) => save.mutateAsync({ item, value })}
      saving={save.isPending}
      submit={() => submit.mutateAsync()}
      submitting={submit.isPending}
      visibility={visibility}
    />
  )
}
