// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { ClinicianCard } from "../ClinicianCard"
import { PracticeAdminsCard } from "../PracticeAdminsCard"
import { PracticeNameSettings } from "../PracticeNameSettings"
import { SettingsCard } from "../ui"
import { useSettingsUserStatus } from "../useSettingsPreferences"

/**
 * Practice > Team: the practice name, editable by an admin. An admin also
 * invites clinicians, and the owner chooses the practice admins.
 */
export function TeamPage() {
  const { data: userStatus } = useSettingsUserStatus()
  const people = usePeopleTerm()

  return (
    <>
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
