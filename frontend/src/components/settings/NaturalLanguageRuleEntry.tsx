// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { PabloSpinner } from "@/components/ui/PabloSpinner"
import { Textarea } from "@/components/ui/textarea"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import { useCreateAvailabilityRule, useParseAvailabilityRules } from "@/hooks/useAvailability"
import { useAppointmentTypes } from "@/hooks/useAppointmentTypes"
import { ApiError } from "@/lib/api/client"
import {
  proposalToCreateRequest,
  type AvailabilityRule,
  type EnforcementLevel,
  type ParseAvailabilityRulesResponse,
  type ProposedAvailabilityRule,
  type RuleType,
} from "@/types/availability"
import { MissingAppointmentTypeOffer } from "@/components/availability/MissingAppointmentTypeOffer"
import { ReadingChoice } from "@/components/availability/ReadingChoice"
import { RuleForm, ruleTypeLabel } from "./AvailabilitySettings"
import { summarize } from "./availabilitySummary"
import { scopeLabel } from "./OtherAvailabilityRulesCard"

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message
  if (err instanceof Error) return err.message
  return "Something went wrong. Please try again."
}

function proposalToRule(proposal: ProposedAvailabilityRule): AvailabilityRule {
  return {
    id: "",
    user_id: "",
    rule_type: proposal.rule_type,
    enforcement: proposal.enforcement,
    params: proposal.params,
    appointment_type_id: proposal.appointment_type_id ?? null,
    allow_other_types: proposal.allow_other_types ?? true,
    created_at: null,
    updated_at: null,
  }
}

interface ProposalCardProps {
  proposal: ProposedAvailabilityRule
  /** The scoped type's name, when the proposal is scoped to one. */
  typeName: string | null
}

function ProposalCard({ proposal, typeName }: ProposalCardProps) {
  const visit = useSessionWords()
  const createMutation = useCreateAvailabilityRule()
  const [editing, setEditing] = useState(false)
  const [created, setCreated] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const rule = proposalToRule(proposal)

  function create(ruleType: RuleType, enforcement: EnforcementLevel, params: Record<string, unknown>) {
    setError(null)
    // The edit form changes type, enforcement and params; the scope the
    // sentence named travels with the proposal either way.
    createMutation.mutate(
      proposalToCreateRequest({ ...proposal, rule_type: ruleType, enforcement, params }),
      {
        onSuccess: () => {
          setCreated(true)
          setEditing(false)
        },
        onError: (err) => setError(errorMessage(err)),
      }
    )
  }

  if (editing) {
    return (
      <RuleForm
        initialRule={rule}
        onCancel={() => setEditing(false)}
        onSubmit={create}
        isSaving={createMutation.isPending}
        submitError={error}
      />
    )
  }

  return (
    <li className="rounded-md border border-neutral-200 px-3 py-2">
      <div className="flex items-center justify-between gap-4">
        <div>
          <p className="text-sm font-medium text-neutral-900">
            {ruleTypeLabel(proposal.rule_type, visit)}
          </p>
          <p className="text-sm text-neutral-600">{summarize(rule, visit)}</p>
          {scopeLabel(rule, typeName) && (
            <p className="text-xs text-neutral-600" data-testid="proposal-type-scope">
              {scopeLabel(rule, typeName)}
            </p>
          )}
          <p className="text-xs text-neutral-500">
            {proposal.enforcement === "hard" ? "Hard — always enforced" : "Soft — allows override"}
          </p>
          {proposal.human_summary && (
            <p className="mt-1 text-xs italic text-neutral-500">{proposal.human_summary}</p>
          )}
        </div>
        <div className="flex shrink-0 gap-2">
          {created ? (
            <span className="text-sm text-green-700">Created</span>
          ) : (
            <>
              <Button
                size="sm"
                onClick={() => create(proposal.rule_type, proposal.enforcement, proposal.params)}
                disabled={createMutation.isPending}
              >
                Create
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setEditing(true)}
                disabled={createMutation.isPending}
              >
                Edit
              </Button>
            </>
          )}
        </div>
      </div>
      {error && (
        <p role="alert" className="mt-2 text-sm text-red-600">
          {error}
        </p>
      )}
    </li>
  )
}

export function NaturalLanguageRuleEntry() {
  const visit = useSessionWords()
  const [text, setText] = useState("")
  const parseMutation = useParseAvailabilityRules()
  const [result, setResult] = useState<ParseAvailabilityRulesResponse | null>(null)
  const [parseError, setParseError] = useState<string | null>(null)
  // The box stays editable while Pablo reads, so a second submit can
  // overtake the first; only the latest one's answer is shown.
  const latestParse = useRef(0)
  const { data: appointmentTypes } = useAppointmentTypes()
  const typeNames = new Map((appointmentTypes?.data ?? []).map((t) => [t.id, t.name]))

  async function parse() {
    if (!text.trim()) return
    const request = ++latestParse.current
    setParseError(null)
    setResult(null)
    try {
      const data = await parseMutation.mutateAsync({ text })
      if (request === latestParse.current) setResult(data)
    } catch (err) {
      if (request === latestParse.current) setParseError(errorMessage(err))
    }
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    parse()
  }

  const missingType =
    result?.refusal_reason === "unknown_appointment_type" ? result.unknown_appointment_type : null

  return (
    <div className="space-y-3 rounded-md border border-neutral-200 p-4">
      <div>
        <Label htmlFor="nl-availability-text">Describe your availability</Label>
        <p className="text-xs text-neutral-500">
          For example: &ldquo;No appointments on Fridays&rdquo; or &ldquo;9 to 5 on
          weekdays&rdquo;. Each result is a proposal you review before it&apos;s created.
        </p>
      </div>

      <form onSubmit={handleSubmit} className="space-y-2">
        <Textarea
          id="nl-availability-text"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="No appointments on Fridays"
          maxLength={1000}
        />
        <div className="flex items-center gap-4">
          <Button type="submit" size="sm" disabled={!text.trim()}>
            Parse
          </Button>
          {parseMutation.isPending ? <PabloSpinner label="Reading your description" /> : null}
        </div>
      </form>

      {parseError && (
        <p role="alert" className="text-sm text-red-600">
          {parseError}
        </p>
      )}

      {missingType ? (
        <MissingAppointmentTypeOffer
          key={missingType}
          name={missingType}
          onCreated={parse}
          onDismiss={() => setResult(null)}
        />
      ) : result?.readings && result.readings.length === 2 ? (
        <ReadingChoice
          question={result.could_not_parse}
          readings={result.readings}
          onPick={(reading) =>
            setResult({ ...result, proposals: reading.proposals, could_not_parse: null, readings: [] })
          }
        />
      ) : (
        result?.could_not_parse && (
          <p className="text-sm text-neutral-600">{result.could_not_parse}</p>
        )
      )}

      {result && result.proposals.length > 0 && (
        <ul className="space-y-2">
          {result.proposals.map((proposal, index) => (
            // Proposals have no stable id until confirmed; index is stable
            // for the lifetime of this parse result.
            <ProposalCard
              key={index}
              proposal={proposal}
              typeName={
                proposal.appointment_type_id
                  ? (typeNames.get(proposal.appointment_type_id) ?? null)
                  : null
              }
            />
          ))}
        </ul>
      )}

      {result?.exclusive && result.existing_conflicting_rules.length > 0 && (
        <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
          <p className="font-medium">
            You also have working hours that aren&apos;t covered by this description:
          </p>
          <ul className="mt-1 list-disc pl-5">
            {result.existing_conflicting_rules.map((rule) => (
              <li key={rule.id}>{summarize(rule, visit)}</li>
            ))}
          </ul>
          <p className="mt-1 text-xs">
            Remove them in the rules list below if you no longer meet then.
          </p>
        </div>
      )}
    </div>
  )
}
