// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  createEstimate,
  getEstimate,
  issueEstimate,
  listDraftEstimates,
  listEstimates,
  updateEstimate,
  voidEstimate,
} from "@/lib/api/goodFaithEstimates"
import { queryKeys } from "@/lib/api/queryKeys"
import { saveFile } from "@/lib/saveFile"
import type {
  EstimateDraftChange,
  GoodFaithEstimate,
  GoodFaithEstimateList,
} from "@/types/goodFaithEstimates"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

const afterWrite = ({ patientId }: { patientId: string }) => [
  queryKeys.goodFaithEstimates.byPatient(patientId),
  queryKeys.goodFaithEstimates.drafts(),
]

export function usePatientEstimates(patientId: string) {
  return useAuthQuery<GoodFaithEstimateList>({
    queryKey: queryKeys.goodFaithEstimates.byPatient(patientId),
    queryFn: () => listEstimates(patientId),
  })
}

/** The dashboard's read: every draft still to issue, across the caller's clients. */
export function useDraftEstimates() {
  return useAuthQuery<GoodFaithEstimateList>({
    queryKey: queryKeys.goodFaithEstimates.drafts(),
    queryFn: () => listDraftEstimates(),
  })
}

export function useCreateEstimate() {
  return useAuthMutation<GoodFaithEstimate, { patientId: string }>({
    mutationFn: ({ patientId }) => createEstimate(patientId),
    invalidateKeys: afterWrite,
  })
}

export function useUpdateEstimate() {
  return useAuthMutation<
    GoodFaithEstimate,
    { patientId: string; estimateId: string; change: EstimateDraftChange }
  >({
    mutationFn: ({ patientId, estimateId, change }) =>
      updateEstimate(patientId, estimateId, change),
    invalidateKeys: afterWrite,
  })
}

/**
 * Issue a draft. The route sends the PDF either way; it is saved only when
 * the estimate was not sent to the client's portal, so the clinician has it
 * to hand over. If the read-back fails the estimate is still issued, so the
 * PDF is saved rather than lost, and the mutation succeeds.
 */
export function useIssueEstimate() {
  return useAuthMutation<GoodFaithEstimate | null, { patientId: string; estimateId: string }>({
    mutationFn: async ({ patientId, estimateId }) => {
      const file = await issueEstimate(patientId, estimateId)
      const issued = await getEstimate(patientId, estimateId).catch(() => null)
      if (issued?.delivered_via !== "portal") {
        saveFile(file.blob, file.filename ?? "good-faith-estimate.pdf")
      }
      return issued
    },
    invalidateKeys: afterWrite,
  })
}

export function useVoidEstimate() {
  return useAuthMutation<GoodFaithEstimate, { patientId: string; estimateId: string }>({
    mutationFn: ({ patientId, estimateId }) => voidEstimate(patientId, estimateId),
    invalidateKeys: afterWrite,
  })
}
