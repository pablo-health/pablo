// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The one-time question about email, shown above the page after sign-in.
 *
 * Only when the server says to ask: an email on file and no answer yet.
 * "Decide later" hides it for this visit and records nothing, so the next
 * sign-in asks again. Any failure hides it too; the question can wait.
 */

"use client"

import { useEffect, useState } from "react"
import { Button } from "@/components/ui/button"
import {
  type EmailConsentAsk,
  type EmailConsentDecision,
  PatientEmailConsentError,
  answerEmailConsent,
  getEmailConsentAsk,
} from "@/lib/api/patientEmailConsent"
import { CardShell } from "./PortalAuthCards"

type State =
  | { kind: "hidden" }
  | { kind: "asking"; wording: NonNullable<EmailConsentAsk["wording"]> }
  | { kind: "answered"; decision: EmailConsentDecision }

export function EmailConsentCard({ sessionToken }: { sessionToken: string }) {
  const [state, setState] = useState<State>({ kind: "hidden" })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    getEmailConsentAsk(sessionToken)
      .then((result) => {
        if (!cancelled && result.ask && result.wording) {
          setState({ kind: "asking", wording: result.wording })
        }
      })
      .catch(() => undefined)
    return () => {
      cancelled = true
    }
  }, [sessionToken])

  if (state.kind === "hidden") return null

  if (state.kind === "answered") {
    return (
      <CardShell testId="portal-email-consent-answered">
        <p className="text-sm text-neutral-700">
          {state.decision === "granted"
            ? "Thanks. Your provider may include information about your care in emails to you."
            : "Thanks. Information about your care will stay in the portal."}
        </p>
      </CardShell>
    )
  }

  const { wording } = state

  async function answer(decision: EmailConsentDecision) {
    setSaving(true)
    setError(null)
    try {
      await answerEmailConsent(sessionToken, decision, wording.digest)
      setState({ kind: "answered", decision })
    } catch (caught) {
      // 409: the wording changed or another tab already answered. Either way
      // the question as shown is no longer the one to answer.
      if (caught instanceof PatientEmailConsentError && caught.status === 409) {
        setState({ kind: "hidden" })
      } else {
        setError("We couldn't save your answer. Try again in a moment.")
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <CardShell testId="portal-email-consent">
      <h2 className="text-lg font-semibold text-neutral-900">{wording.title}</h2>
      <div
        data-testid="portal-email-consent-wording"
        className="prose-sm mt-3 break-words text-sm leading-relaxed text-neutral-800"
        // Built by the server from escaped text and a fixed set of tags; see
        // `backend/app/intake/documents.py`, as for the consent documents.
        dangerouslySetInnerHTML={{ __html: wording.rendered_html }}
      />
      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700">
          {error}
        </p>
      )}
      <div className="mt-5 flex flex-col gap-2">
        <Button
          data-testid="portal-email-consent-yes"
          onClick={() => void answer("granted")}
          disabled={saving}
        >
          Yes, email is OK
        </Button>
        <Button
          data-testid="portal-email-consent-no"
          onClick={() => void answer("declined")}
          disabled={saving}
          variant="outline"
        >
          No, use the portal
        </Button>
        <Button
          data-testid="portal-email-consent-later"
          onClick={() => setState({ kind: "hidden" })}
          disabled={saving}
          variant="link"
        >
          Decide later
        </Button>
      </div>
    </CardShell>
  )
}
