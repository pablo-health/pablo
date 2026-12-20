// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { Button } from "@/components/ui/button"
import { summarize } from "@/components/settings/availabilitySummary"
import { useAvailabilityRules, useDeleteAvailabilityRule } from "@/hooks/useAvailability"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import type { AvailabilityRule, RuleType } from "@/types/availability"

/** Rule types "When it's offered" already shows. */
const SHOWN_AS_WHEN: RuleType[] = ["working_hours", "block_day_of_week"]

export function ownLimits(rules: AvailabilityRule[], appointmentTypeId: string): AvailabilityRule[] {
  return rules.filter(
    (rule) => rule.appointment_type_id === appointmentTypeId && !SHOWN_AS_WHEN.includes(rule.rule_type),
  )
}

/** The clinician's other rules for one service (caps, buffers, blocked dates), each removable. */
export function ServiceOwnLimits({ appointmentTypeId }: { appointmentTypeId: string }) {
  const visit = useSessionWords()
  const { data } = useAvailabilityRules()
  const remove = useDeleteAvailabilityRule()
  const [error, setError] = useState<string | null>(null)

  const limits = ownLimits(data?.data ?? [], appointmentTypeId)
  if (limits.length === 0) return null

  return (
    <div className="grid gap-1" data-testid="service-own-limits">
      <span className="text-[12.5px] font-semibold text-foreground">Your limits for this service</span>
      <ul className="divide-y divide-border">
        {limits.map((rule) => (
          <li key={rule.id} className="flex items-center justify-between gap-4 py-2">
            <p className="text-[12.5px] text-foreground">{summarize(rule, visit)}</p>
            <Button
              size="sm"
              variant="ghost"
              className="text-red-600"
              onClick={() => {
                setError(null)
                remove.mutate(rule.id, { onError: () => setError("That limit could not be removed. Try again.") })
              }}
            >
              Remove
            </Button>
          </li>
        ))}
      </ul>
      {error && (
        <p role="alert" className="text-sm text-red-600">
          {error}
        </p>
      )}
    </div>
  )
}
