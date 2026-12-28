// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useAvailabilityRules } from "@/hooks/useAvailability"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import { LimitsAndBuffersCard } from "../AvailabilitySettings"
import { OtherAvailabilityRulesCard, otherRules } from "../OtherAvailabilityRulesCard"
import { SettingsCard } from "../ui"
import { FLEXIBLE_BREAK_TYPES, RuleListCard } from "./RuleListCard"

/** Limits, breaks and flexible breaks, closed until asked for. */
export function MoreOptions() {
  const visit = useSessionWords()
  const { data } = useAvailabilityRules()
  const hasOtherRules = otherRules(data?.data ?? []).length > 0

  return (
    <details data-testid="availability-more-options" className="group">
      <summary className="cursor-pointer select-none py-2 text-sm font-semibold text-foreground">
        More options
      </summary>
      <div className="space-y-4 pt-2">
        <SettingsCard title="Limits & breaks" flush>
          <LimitsAndBuffersCard />
        </SettingsCard>

        <SettingsCard title="Flexible breaks" description="Time kept free somewhere inside a window, like a lunch that moves." flush>
          <RuleListCard ruleTypes={FLEXIBLE_BREAK_TYPES} empty="No flexible breaks." addLabel="Add a flexible break" />
        </SettingsCard>

        {hasOtherRules && (
          <SettingsCard
            title="More rules"
            description={`Weekly limits and breaks before ${visit.many}.`}
            flush
          >
            <OtherAvailabilityRulesCard />
          </SettingsCard>
        )}
      </div>
    </details>
  )
}
