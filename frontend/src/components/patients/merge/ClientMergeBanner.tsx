// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * On a chart another record was merged into: when, and for the practice
 * owner while undo is open, until when and the undo itself.
 */

import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { useToast } from "@/components/ui/Toast"
import { useAuthQuery } from "@/hooks/useAuthQuery"
import { fetchMerges, fetchUndoPreview, undoMerge, type MergeRecord } from "@/lib/api/clientMerge"
import { queryKeys } from "@/lib/api/queryKeys"
import { formatDate, LONG_DATE } from "@/lib/dates"
import { mergeErrorText } from "./mergeErrors"
import { countsByKind, editedFieldNames } from "./mergeRows"

interface ClientMergeBannerProps {
  patientId: string
  isOwner: boolean
  /** The viewer arrived from the merged-away record's address. */
  arrivedFromMerged?: boolean
}

export function ClientMergeBanner({ patientId, isOwner, arrivedFromMerged }: ClientMergeBannerProps) {
  const merges = useAuthQuery({
    queryKey: queryKeys.clientMerges(patientId),
    queryFn: () => fetchMerges(patientId),
  })
  const [undoing, setUndoing] = useState(false)
  const latest = merges.data?.find((m) => m.state === "done" && m.survivor_id === patientId)
  if (!latest) return null

  const merged = formatDate(latest.merged_at, LONG_DATE)
  const undoOpen = isOwner && latest.undo_until !== null
  return (
    <div
      role="status"
      data-testid="client-merge-banner"
      className="flex flex-wrap items-center gap-3 rounded-md border border-neutral-200 bg-neutral-50 p-3 text-sm"
    >
      <p className="flex-1">
        {arrivedFromMerged
          ? `The record you opened was merged into this one on ${merged}.`
          : `Another record was merged into this one on ${merged}.`}
        {undoOpen && ` You can undo this until ${formatDate(latest.undo_until!, LONG_DATE)}.`}
      </p>
      {undoOpen && (
        <>
          <Button variant="outline" size="sm" onClick={() => setUndoing(true)}>
            Undo merge
          </Button>
          {undoing && <UndoDialog merge={latest} onClose={() => setUndoing(false)} />}
        </>
      )}
    </div>
  )
}

function UndoDialog({ merge, onClose }: { merge: MergeRecord; onClose: () => void }) {
  const queryClient = useQueryClient()
  const { showToast } = useToast()
  const [problem, setProblem] = useState<string | null>(null)
  const preview = useAuthQuery({
    queryKey: queryKeys.clientMergeUndoPreview(merge.merge_id),
    queryFn: () => fetchUndoPreview(merge.merge_id),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  })
  const undo = useMutation({ mutationFn: () => undoMerge(merge.merge_id) })

  const submit = async () => {
    if (undo.isPending) return
    try {
      await undo.mutateAsync()
      onClose()
      showToast("Merge undone.", "success")
      for (const id of [merge.survivor_id, merge.merged_id]) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.clientMerges(id) })
      }
      void queryClient.invalidateQueries({ queryKey: queryKeys.patients.all })
    } catch (error) {
      setProblem(mergeErrorText(error, { undo: true }))
    }
  }

  const added = preview.data ? countsByKind(preview.data.added_since) : ""
  const edited = preview.data ? editedFieldNames(preview.data.kept_edits) : ""
  const refused = problem ?? (preview.error ? mergeErrorText(preview.error, { undo: true }) : null)
  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent data-testid="client-merge-undo">
        <DialogHeader>
          <DialogTitle>Undo this merge?</DialogTitle>
          <DialogDescription>This separates the two records again.</DialogDescription>
        </DialogHeader>
        {preview.isLoading && <p className="text-sm text-neutral-500">Loading...</p>}
        {added && <p className="text-sm">Added since the merge, staying here: {added}.</p>}
        {edited && <p className="text-sm">Edited since the merge, keeping the edits: {edited}.</p>}
        {refused && (
          <p role="alert" className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">
            {refused}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={submit}>{undo.isPending ? "Undoing..." : "Undo merge"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
