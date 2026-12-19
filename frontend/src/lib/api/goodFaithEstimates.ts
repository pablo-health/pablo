// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Good Faith Estimates on a client's record (`app.routes.good_faith_estimates`).
 *
 * Issuing answers with the PDF; whether it went to the portal or is the
 * clinician's to hand over is on the estimate read back afterwards.
 */

import type {
  EstimateDraftChange,
  GoodFaithEstimate,
  GoodFaithEstimateList,
} from "@/types/goodFaithEstimates"
import { get, getFile, patch, post, postFile, type DownloadedFile } from "./client"

const base = (patientId: string) => `/api/patients/${patientId}/good-faith-estimates`

export function listEstimates(patientId: string, token?: string): Promise<GoodFaithEstimateList> {
  return get<GoodFaithEstimateList>(base(patientId), token)
}

/** Every draft on the caller's clients, soonest due first, each naming its client. */
export function listDraftEstimates(token?: string): Promise<GoodFaithEstimateList> {
  return get<GoodFaithEstimateList>("/api/good-faith-estimates/drafts", token)
}

export function getEstimate(
  patientId: string,
  estimateId: string,
  token?: string,
): Promise<GoodFaithEstimate> {
  return get<GoodFaithEstimate>(`${base(patientId)}/${estimateId}`, token)
}

/** A draft filled from the client's next booking. */
export function createEstimate(patientId: string, token?: string): Promise<GoodFaithEstimate> {
  return post<GoodFaithEstimate>(base(patientId), {}, token)
}

export function updateEstimate(
  patientId: string,
  estimateId: string,
  change: EstimateDraftChange,
  token?: string,
): Promise<GoodFaithEstimate> {
  return patch<GoodFaithEstimate>(`${base(patientId)}/${estimateId}`, change, token)
}

export function issueEstimate(
  patientId: string,
  estimateId: string,
  token?: string,
): Promise<DownloadedFile> {
  return postFile(`${base(patientId)}/${estimateId}/issue`, {}, token)
}

export function voidEstimate(
  patientId: string,
  estimateId: string,
  token?: string,
): Promise<GoodFaithEstimate> {
  return post<GoodFaithEstimate>(`${base(patientId)}/${estimateId}/void`, {}, token)
}

export function downloadEstimate(
  patientId: string,
  estimateId: string,
  token?: string,
): Promise<DownloadedFile> {
  return getFile(`${base(patientId)}/${estimateId}/pdf`, token)
}
