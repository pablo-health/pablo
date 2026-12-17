// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  createEstimate,
  getEstimate,
  issueEstimate,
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
]

export function usePatientEstimates(patientId: string) {
  return useAuthQuery<GoodFaithEstimateList>({
    queryKey: queryKeys.goodFaithEstimates.byPatient(patientId),
    queryFn: () => listEstimates(patientId),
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
 * to hand over.
 */
export function useIssueEstimate() {
  return useAuthMutation<GoodFaithEstimate, { patientId: string; estimateId: string }>({
    mutationFn: async ({ patientId, estimateId }) => {
      const file = await issueEstimate(patientId, estimateId)
      const issued = await getEstimate(patientId, estimateId)
      if (issued.delivered_via !== "portal") {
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
