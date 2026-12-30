// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import {
  useAvailabilityRules,
  useCreateAvailabilityRule,
  useDeleteAvailabilityRule,
  useUpdateAvailabilityRule,
} from "@/hooks/useAvailability"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import { isPracticeWide } from "@/types/availability"
import type { AvailabilityRule, EnforcementLevel, RuleType } from "@/types/availability"
import { RuleForm, errorMessage } from "../AvailabilitySettings"
import { summarize, timeOffDates } from "../availabilitySummary"

export const TIME_OFF_TYPES: RuleType[] = ["block_date_range", "block_specific_dates"]
export const FLEXIBLE_BREAK_TYPES: RuleType[] = ["floating_block"]

interface RuleListCardProps {
  ruleTypes: RuleType[]
  empty: string
  addLabel: string
  /** A colleague's time off: added and removed for them; an edit is only ever the caller's own. */
  userId?: string | null
}

/** The practice-wide rules of a few kinds, each with Edit and Remove, and a way to add one. */
export function RuleListCard({ ruleTypes, empty, addLabel, userId = null }: RuleListCardProps) {
  const visit = useSessionWords()
  const { data, isLoading, error } = useAvailabilityRules(undefined, userId)
  const createMutation = useCreateAvailabilityRule(undefined, userId)
  const updateMutation = useUpdateAvailabilityRule()
  const deleteMutation = useDeleteAvailabilityRule(undefined, userId)

  const [formOpen, setFormOpen] = useState(false)
  const [editingRule, setEditingRule] = useState<AvailabilityRule | null>(null)
  const [formError, setFormError] = useState<string | null>(null)
  const [listError, setListError] = useState<string | null>(null)

  const listed = (data?.data ?? []).filter(
    (rule) => ruleTypes.includes(rule.rule_type) && isPracticeWide(rule)
  )

  function openForm(rule: AvailabilityRule | null) {
    setEditingRule(rule)
    setFormError(null)
    setFormOpen(true)
  }

  function closeForm() {
    setFormOpen(false)
    setEditingRule(null)
    setFormError(null)
  }

  function handleFormSubmit(ruleType: RuleType, enforcement: EnforcementLevel, params: Record<string, unknown>) {
    const handlers = { onSuccess: closeForm, onError: (err: unknown) => setFormError(errorMessage(err)) }
    if (editingRule) {
      updateMutation.mutate({ ruleId: editingRule.id, data: { rule_type: ruleType, enforcement, params } }, handlers)
    } else {
      createMutation.mutate({ rule_type: ruleType, enforcement, params }, handlers)
    }
  }

  function handleDelete(rule: AvailabilityRule) {
    const question = TIME_OFF_TYPES.includes(rule.rule_type)
      ? `Remove time off for ${timeOffDates(rule)}?`
      : `Remove this? ${summarize(rule, visit)}`
    if (!window.confirm(question)) return
    setListError(null)
    deleteMutation.mutate(rule.id, { onError: (err) => setListError(errorMessage(err)) })
  }

  if (isLoading) {
    return (
      <div className="px-[22px] py-4">
        <Skeleton className="h-12 w-full" />
      </div>
    )
  }

  if (error) {
    return (
      <p role="alert" className="px-[22px] py-4 text-sm text-red-600">
        This list didn&apos;t load. Refresh the page to try again.
      </p>
    )
  }

  return (
    <div className="px-[22px] py-3.5">
      {listed.length === 0 ? (
        <p className="pb-3 text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="divide-y divide-border">
          {listed.map((rule) => (
            <li key={rule.id} className="flex items-center justify-between gap-4 py-3 first:pt-0">
              <div>
                <p className="text-sm text-foreground">
                  {TIME_OFF_TYPES.includes(rule.rule_type) ? timeOffDates(rule) : summarize(rule, visit)}
                </p>
                {rule.enforcement === "soft" && (
                  <p className="text-[12.5px] text-muted-foreground">Can be booked, with a warning</p>
                )}
              </div>
              <div className="flex shrink-0 gap-2">
                {!userId && (
                  <Button size="sm" variant="ghost" onClick={() => openForm(rule)}>
                    Edit
                  </Button>
                )}
                <Button size="sm" variant="ghost" className="text-red-600" onClick={() => handleDelete(rule)}>
                  Remove
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {listError && (
        <p role="alert" className="pb-2 text-sm text-red-600">
          {listError}
        </p>
      )}

      {formOpen ? (
        <div className="pt-2">
          <RuleForm
            initialRule={editingRule}
            ruleTypes={ruleTypes}
            addLabel={addLabel}
            onCancel={closeForm}
            onSubmit={handleFormSubmit}
            isSaving={createMutation.isPending || updateMutation.isPending}
            submitError={formError}
          />
        </div>
      ) : (
        <Button size="sm" onClick={() => openForm(null)}>
          {addLabel}
        </Button>
      )}
    </div>
  )
}
