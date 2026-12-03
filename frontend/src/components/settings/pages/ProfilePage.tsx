// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { PeopleTermSettings } from "../PeopleTermSettings"
import { ProfileSettings } from "../ProfileSettings"
import { ProviderTypeSettings } from "../ProviderTypeSettings"
import { SettingsCard } from "../ui"
import { useSettingsPreferences, useSettingsUserStatus } from "../useSettingsPreferences"

/**
 * You > Profile: a display name, the clinician type, and whether the app says
 * clients or patients. The practice name and its clinicians are on Practice > Team.
 */
export function ProfilePage() {
  const { preferences, save, isSaving } = useSettingsPreferences()
  const { data: userStatus } = useSettingsUserStatus()

  if (!preferences) return null

  return (
    <>
      <SettingsCard title="You" description="Shown on notes, reports and anything Pablo sends on your behalf.">
        <ProfileSettings preferences={preferences} onSave={save} isSaving={isSaving} />
      </SettingsCard>

      <SettingsCard
        title="Clinician type"
        description="Sets the note template and prompts Pablo uses for your visits."
      >
        <ProviderTypeSettings currentValue={userStatus?.provider_type ?? null} />
      </SettingsCard>

      <SettingsCard
        // people-term-ok: this card is the choice between the two words
        title="Clients or patients"
        description="Pablo chooses from your clinician type and license. You can change it here."
      >
        <PeopleTermSettings />
      </SettingsCard>
    </>
  )
}
