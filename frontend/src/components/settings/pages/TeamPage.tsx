// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { ClinicianCard } from "../ClinicianCard"
import { PracticeNameSettings } from "../PracticeNameSettings"
import { TeamMembersCard } from "../TeamMembersCard"
import { SettingsCard } from "../ui"
import { useSettingsUserStatus } from "../useSettingsPreferences"

/**
 * Practice > Team: the practice name and its members, both changeable by the
 * owner or an admin, who also invites clinicians and staff members.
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

      {userStatus?.practice_id !== undefined && (
        <TeamMembersCard
          canManage={userStatus.is_practice_admin === true}
          isOwner={userStatus.is_practice_owner === true}
        />
      )}

      {userStatus?.is_practice_admin === true && <ClinicianCard />}
    </>
  )
}
