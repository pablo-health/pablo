// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { AvailabilityExtras } from "../settingsSlots.extensions"
import { SettingsCard } from "../ui"
import { MoreOptions } from "../availability/MoreOptions"
import { RuleListCard, TIME_OFF_TYPES } from "../availability/RuleListCard"
import { WeekCard } from "../availability/WeekCard"

/**
 * Practice > Availability: the painted week, time off, and the rest closed
 * under More options. The calendar's window comes from the week's hours.
 */
export function AvailabilityPage() {
  return (
    <>
      <SettingsCard
        title="Your week"
        description="Paint the hours you work. A gap is a break. An empty day is a day off."
      >
        <WeekCard />
      </SettingsCard>

      <AvailabilityExtras />

      <SettingsCard title="Time off" description="Dates you're away." flush>
        <RuleListCard ruleTypes={TIME_OFF_TYPES} empty="No time off yet." addLabel="Add time off" />
      </SettingsCard>

      <MoreOptions />
    </>
  )
}
