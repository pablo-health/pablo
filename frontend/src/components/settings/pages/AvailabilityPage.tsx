// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { useAvailabilityWeek, useWeekClinicians } from "@/hooks/useAvailabilityWeek"
import { AvailabilityExtras } from "../settingsSlots.extensions"
import { SettingsCard } from "../ui"
import { useSettingsUserStatus } from "../useSettingsPreferences"
import { MoreOptions } from "../availability/MoreOptions"
import { RuleListCard, TIME_OFF_TYPES } from "../availability/RuleListCard"
import { WeekCard } from "../availability/WeekCard"
import { WhoseWeekMenu } from "../availability/WhoseWeekMenu"

/**
 * Practice > Availability: the painted week, time off, and the rest closed
 * under More options. An owner or admin may open a colleague's week and time
 * off; limits and the rest stay each clinician's own.
 */
export function AvailabilityPage() {
  const [userId, setUserId] = useState<string | null>(null)
  const { data: status } = useSettingsUserStatus()
  const isAdmin = status?.is_practice_admin === true
  const { data: clinicians } = useWeekClinicians(isAdmin)
  const { data: ownWeek } = useAvailabilityWeek()
  const colleagues = (clinicians?.data ?? []).filter((c) => c.user_id !== ownWeek?.user_id)
  const colleague = colleagues.find((c) => c.user_id === userId) ?? null

  return (
    <>
      {isAdmin && colleagues.length > 0 && (
        <WhoseWeekMenu colleagues={colleagues} userId={colleague?.user_id ?? null} onChange={setUserId} />
      )}

      <SettingsCard
        title={colleague ? `${colleague.name}'s week` : "Your week"}
        description={
          colleague
            ? "Paint the hours they work. A gap is a break. An empty day is a day off."
            : "Paint the hours you work. A gap is a break. An empty day is a day off."
        }
      >
        <WeekCard key={colleague?.user_id ?? "mine"} userId={colleague?.user_id ?? null} />
      </SettingsCard>

      {!colleague && <AvailabilityExtras />}

      <SettingsCard
        title="Time off"
        description={colleague ? `Dates ${colleague.name} is away.` : "Dates you're away."}
        flush
      >
        <RuleListCard
          key={colleague?.user_id ?? "mine"}
          ruleTypes={TIME_OFF_TYPES}
          empty="No time off yet."
          addLabel="Add time off"
          userId={colleague?.user_id ?? null}
        />
      </SettingsCard>

      {!colleague && <MoreOptions />}
    </>
  )
}
