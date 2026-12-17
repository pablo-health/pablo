// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The client's own Good Faith Estimates, on a patient session token (the
 * same bare `fetch` as `patientDocuments.ts`: there is no signed-in
 * clinician here). The routes list issued estimates only.
 */

import { buildApiUrl, filenameFromDisposition, type DownloadedFile } from "@/lib/api/client"
import type { GoodFaithEstimate, GoodFaithEstimateList } from "@/types/goodFaithEstimates"

const BASE = "/api/patient/good-faith-estimates"

/** A failed request. Carries the status and no part of the payload. */
export class PatientEstimatesError extends Error {
  constructor(public status: number) {
    super(`Estimate request failed (${status})`)
    this.name = "PatientEstimatesError"
  }
}

async function send(sessionToken: string, path: string, method = "GET"): Promise<Response> {
  const response = await fetch(buildApiUrl(`${BASE}${path}`), {
    method,
    headers: { Authorization: `Bearer ${sessionToken}` },
  })
  if (!response.ok) throw new PatientEstimatesError(response.status)
  return response
}

export async function listMyEstimates(sessionToken: string): Promise<GoodFaithEstimateList> {
  return (await (await send(sessionToken, "")).json()) as GoodFaithEstimateList
}

export async function downloadMyEstimate(
  sessionToken: string,
  estimateId: string,
): Promise<DownloadedFile> {
  const response = await send(sessionToken, `/${encodeURIComponent(estimateId)}/pdf`)
  return {
    blob: await response.blob(),
    filename: filenameFromDisposition(response.headers.get("content-disposition")),
  }
}

export async function acknowledgeMyEstimate(
  sessionToken: string,
  estimateId: string,
): Promise<GoodFaithEstimate> {
  const path = `/${encodeURIComponent(estimateId)}/acknowledge`
  return (await (await send(sessionToken, path, "POST")).json()) as GoodFaithEstimate
}

/** Ask the practice for a new estimate; asking again while one is pending adds nothing. */
export async function requestNewEstimate(sessionToken: string): Promise<void> {
  await send(sessionToken, "/request", "POST")
}
