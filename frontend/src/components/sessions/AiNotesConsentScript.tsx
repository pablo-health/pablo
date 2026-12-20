// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { useAiNotesConsentSetting } from "@/hooks/useAiConsent"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"
import type { SessionWords } from "@/lib/peopleTerm"
import { AUDIO_RETENTION_ON_SIGNING } from "@/lib/api/practices"

/** A retention window as someone would say it: "1 year", "2 years", "90 days". */
export function formatRetention(days: number): string {
  if (days % 365 === 0) {
    const years = days / 365
    return years === 1 ? "1 year" : `${years} years`
  }
  return days === 1 ? "1 day" : `${days} days`
}

/**
 * What the clinician reads aloud before recording. Spoken to the client, so
 * it says "you" and needs no word for them.
 *
 * Four things and nothing else: what is recorded, that AI drafts the note and
 * the clinician reviews it, how long the audio is kept (the practice's stored
 * setting, whether or not its control is shown in Settings), and that the
 * client can say no at any time.
 */
export function consentScript(retentionDays: number, visit: SessionWords): string[] {
  return [
    `I've started recording our ${visit.one}.`,
    "The recording is turned into a written transcript, and an AI tool uses it to draft my notes. I read and correct every note myself.",
    // The practice's setting, and no more. 0 is enforced by signing itself,
    // so the script can say it plainly; for a number of days, whether deletion
    // runs at the end is the deployment's, so the script does not promise it.
    retentionDays === AUDIO_RETENTION_ON_SIGNING
      ? "The audio is deleted once your note is signed."
      : `The audio is kept for up to ${formatRetention(retentionDays)}.`,
    "You can say no, now or at any time.",
    "Is that all right with you?",
  ]
}

/**
 * A button that opens the read-aloud script. Renders nothing unless the
 * practice asks clients and takes a spoken answer, or before the setting has
 * loaded.
 */
export function AiNotesConsentScriptButton({ className }: { className?: string }) {
  const { data: setting } = useAiNotesConsentSetting()
  const [open, setOpen] = useState(false)
  const people = usePeopleTerm()
  const visit = useSessionWords()

  if (!setting?.ask_clients_about_ai_notes || !setting.accept_verbal_ai_notes_consent) return null

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className={className ?? "text-sm text-primary-700 hover:underline"}
      >
        Consent script
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Asking about AI-assisted notes</DialogTitle>
            {/* Read once recording has started, so the answer is on the
                recording itself rather than only on the chart. */}
            <DialogDescription>
              Start recording, then read this aloud so the answer is on the recording.
            </DialogDescription>
          </DialogHeader>
          <blockquote
            data-testid="ai-notes-consent-script"
            className="space-y-2 border-l-2 border-primary-200 pl-4 text-[15px] leading-relaxed text-neutral-900"
          >
            {consentScript(setting.audio_retention_days, visit).map((line) => (
              <p key={line}>{line}</p>
            ))}
          </blockquote>
          <p className="text-sm text-neutral-600">
            Record the {people.one}&apos;s answer on their chart.
          </p>
        </DialogContent>
      </Dialog>
    </>
  )
}
