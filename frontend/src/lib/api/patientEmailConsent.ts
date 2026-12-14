// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Patient-side client for the email question: whether to ask, and the answer.
 *
 * A bare `fetch` carrying the patient session token, like the other portal
 * clients. Nothing here takes a patient id; the routes read it off the token.
 */

import { buildApiUrl } from "@/lib/api/client"

const URL_PATH = "/api/patient/email-consent"

export type EmailConsentDecision = "granted" | "declined"

export interface EmailConsentAsk {
  ask: boolean
  wording: { title: string; rendered_html: string; digest: string } | null
}

/** A failed request. Carries the status and no part of the payload. */
export class PatientEmailConsentError extends Error {
  constructor(public status: number) {
    super(`Patient email consent request failed (${status})`)
    this.name = "PatientEmailConsentError"
  }
}

async function request<T>(sessionToken: string, init?: RequestInit): Promise<T> {
  const response = await fetch(buildApiUrl(URL_PATH), {
    ...init,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${sessionToken}` },
  })
  if (!response.ok) throw new PatientEmailConsentError(response.status)
  return (await response.json()) as T
}

/** Whether to ask this client about email, and the practice's wording. */
export function getEmailConsentAsk(sessionToken: string): Promise<EmailConsentAsk> {
  return request<EmailConsentAsk>(sessionToken)
}

/** The client's answer, against the digest of the wording they read. */
export function answerEmailConsent(
  sessionToken: string,
  decision: EmailConsentDecision,
  wordingDigest: string,
): Promise<{ decision: EmailConsentDecision }> {
  return request(sessionToken, {
    method: "POST",
    body: JSON.stringify({ decision, wording_digest: wordingDigest }),
  })
}
