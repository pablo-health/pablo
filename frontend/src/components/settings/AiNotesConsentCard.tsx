// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * AiNotesConsentCard
 *
 * Whether the practice asks each client to agree to AI-assisted notes (on by
 * default), and whether it also takes a spoken answer at the start of a
 * session (off by default). Asking, recording waits for the client's signed
 * consent form and each session note shows the client's answer; taking a
 * spoken answer too adds the read-aloud script and lets recording start
 * without the form. The answer stays on the chart either way, which is why
 * the description does not mention it.
 *
 * Shown whatever the audio-retention flag says: the script reads the stored
 * retention window, not the retention control.
 */

"use client"

import { SavedIndicator, SettingsCard, SettingsRow, Toggle, useSavedFlash } from "@/components/settings/ui"
import { useAiNotesConsentSetting, useUpdateAiNotesConsentSetting } from "@/hooks/useAiConsent"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"

export function AiNotesConsentCard() {
  const { data: setting } = useAiNotesConsentSetting()
  const update = useUpdateAiNotesConsentSetting()
  const people = usePeopleTerm()
  const visit = useSessionWords()
  const { saved, flashSaved } = useSavedFlash()
  const label = `Ask ${people.many} to agree to AI-assisted notes`
  const verbalLabel = `I also take verbal consent at the start of a ${visit.one}`
  const ownerOnly = setting && !setting.can_change ? "Only the practice owner can change this." : null
  const locked = !setting || !setting.can_change || update.isPending

  return (
    <SettingsCard title="AI-assisted notes" flush>
      <SettingsRow
        label={label}
        description={
          ownerOnly ??
          `Recording waits for the ${people.one}'s signed consent form, and each ${visit.one} note shows their answer.`
        }
      >
        <SavedIndicator saved={saved} />
        <Toggle
          label={label}
          checked={setting?.ask_clients_about_ai_notes ?? true}
          disabled={locked}
          onChange={(next) => update.mutate({ ask_clients_about_ai_notes: next }, { onSuccess: flashSaved })}
        />
      </SettingsRow>
      {setting?.ask_clients_about_ai_notes && (
        <SettingsRow
          label={verbalLabel}
          description={
            ownerOnly ??
            `Start recording before the ${people.one} signs the form, and ask aloud with a script.`
          }
        >
          <Toggle
            label={verbalLabel}
            checked={setting.accept_verbal_ai_notes_consent}
            disabled={locked}
            onChange={(next) =>
              update.mutate({ accept_verbal_ai_notes_consent: next }, { onSuccess: flashSaved })
            }
          />
        </SettingsRow>
      )}
      {update.isError && (
        <p role="alert" className="px-[22px] pb-3 text-sm text-red-600">
          That didn&apos;t save. Try again.
        </p>
      )}
    </SettingsCard>
  )
}
