// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { ClinicianCard } from "../ClinicianCard"
import { PeopleTermSettings } from "../PeopleTermSettings"
import { PracticeAdminsCard } from "../PracticeAdminsCard"
import { PracticeNameSettings } from "../PracticeNameSettings"
import { ProfileSettings } from "../ProfileSettings"
import { ProviderTypeSettings } from "../ProviderTypeSettings"
import { SettingsCard } from "../ui"
import { useSettingsPreferences, useSettingsUserStatus } from "../useSettingsPreferences"

/**
 * You > Profile.
 *
 * Edits a display name, the clinician type, whether the app says clients or
 * patients, and — for the practice owner or a practice admin — the practice
 * name and invites clinicians. The owner also sets the practice's default
 * word and chooses the practice admins. The rest of the profile (licence, NPI, address, phone,
 * timezone) lives on the billing pages or arrives with the fields behind it.
 */
export function ProfilePage() {
  const { preferences, save, isSaving } = useSettingsPreferences()
  const { data: userStatus } = useSettingsUserStatus()
  const people = usePeopleTerm()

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

      {userStatus?.practice_name !== undefined && (
        <SettingsCard
          title="Practice"
          description={`The name your ${people.many} see in the portal and on forms.`}
        >
          <PracticeNameSettings
            currentName={userStatus.practice_name}
            canEdit={userStatus.is_practice_admin === true}
          />
        </SettingsCard>
      )}

      {userStatus?.is_practice_admin === true && (
        <ClinicianCard isOwner={userStatus.is_practice_owner === true} />
      )}

      {userStatus?.is_practice_owner === true && <PracticeAdminsCard />}
    </>
  )
}
