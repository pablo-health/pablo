// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Credentialing checklist API
 *
 * Type-safe wrappers for /api/credentialing/checklist — the tiered question set,
 * its per-tier progress, and the Tier-0 confirmations.
 */

import type {
  Confirmation,
  ConfirmationPayload,
  ChecklistAnswers,
  ChecklistSurface,
  NppesLookup,
  NppesSearchQuery,
  NppesSearchResult,
  NewPanelApplication,
  PanelApplication,
  PanelApplicationChanges,
  PanelApplications,
  PayerAuthorizationStatus,
  SignPayerAuthorization,
} from "@/types/credentialing"
import { del, get, patch, post, put } from "./client"

/**
 * The question set for this clinician, with what she has already answered.
 *
 * `supervised` and `prescriber` override what the record says. The wizard
 * passes them while she is answering the fork, because the answer has to
 * narrow the same page it was given on.
 */
export async function getChecklist(
  options: { supervised?: boolean; prescriber?: boolean } = {},
  token?: string,
): Promise<ChecklistSurface> {
  const params = new URLSearchParams()
  if (options.supervised !== undefined) {
    params.set("supervised", String(options.supervised))
  }
  if (options.prescriber !== undefined) {
    params.set("prescriber", String(options.prescriber))
  }
  const query = params.toString()
  return get<ChecklistSurface>(
    `/api/credentialing/checklist${query ? `?${query}` : ""}`,
    token,
  )
}

export async function listConfirmations(
  token?: string,
): Promise<Confirmation[]> {
  return get<Confirmation[]>("/api/credentialing/checklist/confirmations", token)
}

export async function recordConfirmation(
  fieldKey: string,
  payload: ConfirmationPayload,
  token?: string,
): Promise<Confirmation> {
  return put<Confirmation>(
    `/api/credentialing/checklist/confirmations/${fieldKey}`,
    payload,
    token,
  )
}

/** Partial by design: an unmentioned answer keeps its current value. */
export async function saveChecklistAnswers(
  answers: ChecklistAnswers,
  token?: string,
): Promise<Record<string, unknown>> {
  return patch<Record<string, unknown>>(
    "/api/credentialing/checklist/answers",
    answers,
    token,
  )
}

/**
 * Look one NPI up in the public registry.
 *
 * Nothing is written by this. What comes back is presented for her to confirm,
 * and the confirmation is what promotes it onto her record.
 */
export async function lookUpNpi(npi: string, token?: string): Promise<NppesLookup> {
  return get<NppesLookup>(`/api/credentialing/nppes/${encodeURIComponent(npi)}`, token)
}

/**
 * Find a provider by name, for someone who cannot recall ten digits.
 *
 * Surname is required; state is what makes the answer usable — a common name
 * returns dozens of people nationally and one within a state.
 */
export async function searchNpi(
  query: NppesSearchQuery,
  token?: string,
): Promise<NppesSearchResult> {
  const params = new URLSearchParams({ last_name: query.last_name })
  if (query.first_name) params.set("first_name", query.first_name)
  if (query.state) params.set("state", query.state)
  return get<NppesSearchResult>(`/api/credentialing/nppes?${params.toString()}`, token)
}

/**
 * Where each of her panel applications stands, hers to act on first.
 *
 * The order is the API's rather than the screen's — see `panels.list_for` on
 * the backend. A second sort here would be a second opinion about what she
 * should look at first, and the two would drift.
 */
export async function listPanelApplications(
  token?: string,
): Promise<PanelApplications> {
  return get<PanelApplications>("/api/credentialing/panel-applications", token)
}

/** Add an application she filed herself. */
export async function createPanelApplication(
  application: NewPanelApplication,
  token?: string,
): Promise<PanelApplication> {
  return post<PanelApplication>("/api/credentialing/panel-applications", application, token)
}

/** Change an application she filed. Only the fields named are changed. */
export async function updatePanelApplication(
  id: string,
  changes: PanelApplicationChanges,
  token?: string,
): Promise<PanelApplication> {
  return patch<PanelApplication>(
    `/api/credentialing/panel-applications/${encodeURIComponent(id)}`,
    changes,
    token,
  )
}

/** Remove an application she filed. */
export async function deletePanelApplication(id: string, token?: string): Promise<void> {
  return del<void>(`/api/credentialing/panel-applications/${encodeURIComponent(id)}`, token)
}

/** Whether Pablo may apply to panels for her, and under which version. */
export async function getPayerAuthorization(
  token?: string,
): Promise<PayerAuthorizationStatus> {
  return get<PayerAuthorizationStatus>(
    "/api/credentialing/payer-authorization",
    token,
  )
}

/**
 * The text she is being asked to sign.
 *
 * Served from disk, not from her signed row — this is what an UNSIGNED
 * clinician reads before deciding. What she already signed is kept verbatim on
 * the backend and is the authority for anything done under it.
 */
export async function readPayerAuthorization(
  version?: string,
  token?: string,
): Promise<string> {
  const query = version ? `?version=${encodeURIComponent(version)}` : ""
  return get<string>(
    `/api/credentialing/payer-authorization/document${query}`,
    token,
  )
}

export async function signPayerAuthorization(
  payload: SignPayerAuthorization,
  token?: string,
): Promise<PayerAuthorizationStatus> {
  return post<PayerAuthorizationStatus>(
    "/api/credentialing/payer-authorization",
    payload,
    token,
  )
}

/** Withdraw it. Never an error, even when there was nothing to withdraw. */
export async function revokePayerAuthorization(
  token?: string,
): Promise<PayerAuthorizationStatus> {
  return del<PayerAuthorizationStatus>(
    "/api/credentialing/payer-authorization",
    token,
  )
}
