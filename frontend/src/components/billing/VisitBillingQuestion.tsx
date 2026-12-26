// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * The billing question signing left open on a visit, in plain words. Read-only
 * until claims bill the visit's codes instead of the note's review: offered
 * sooner, a choice here would not be what gets billed.
 */

import { useSetVisitCodes, useVisitCodes } from "@/hooks/useVisitCodes"
import type { SetVisitCodesRequest, VisitCodes } from "@/types/visitCodes"
import { Button } from "@/components/ui/button"

const ADD_ONS: [string, string][] = [
  ["90833", "around 30 minutes"],
  ["90836", "around 45 minutes"],
  ["90838", "60 minutes or more"],
]

interface Choice {
  label: string
  codes: SetVisitCodesRequest
}

/** The question and its answers; `null` when the visit has none. */
export function openQuestion(codes: VisitCodes): { text: string; choices: Choice[] } | null {
  const em = codes.note_em_code
  if (codes.billing_question === "add_on_undecided" && em) {
    return {
      text: "Add-on not decided: the note has psychotherapy but no confirmed minutes.",
      choices: [
        ...ADD_ONS.map(([code, length]) => ({
          label: `${code}, ${length}`,
          codes: { service_code: em, add_on_code: code },
        })),
        { label: "No add-on", codes: { service_code: em, add_on_code: null } },
      ],
    }
  }
  const [computed, stated] = codes.billing_question_codes ?? []
  if (codes.billing_question === "code_undecided" && computed && stated) {
    return {
      text: `Code not decided: the decision-making choices give ${computed}, but the note says ${stated}.`,
      choices: [computed, stated].map((code) => ({
        label: `Bill ${code}`,
        codes: { service_code: code, add_on_code: codes.note_add_on_code },
      })),
    }
  }
  return null
}

interface Props {
  appointmentId: string
  /** Offer the visit's own clinician the answers. Off until claims bill the visit's codes. */
  choicesOpen?: boolean
}

export function VisitBillingQuestion({ appointmentId, choicesOpen = false }: Props) {
  const { data } = useVisitCodes(appointmentId)
  const answer = useSetVisitCodes(appointmentId)
  const question = data ? openQuestion(data) : null
  if (!data || !question) return null
  return (
    <div className="grid gap-2 rounded-md border border-amber-200 bg-amber-50 p-3 text-sm">
      <p className="text-neutral-900">{question.text}</p>
      {data.codes_reopened ? (
        <p className="text-neutral-600">The note is unlocked; sign it again first.</p>
      ) : (
        choicesOpen &&
        data.may_choose && (
          <div className="flex flex-wrap gap-2">
            {question.choices.map((choice) => (
              <Button
                key={choice.label}
                type="button"
                size="sm"
                variant="outline"
                disabled={answer.isPending}
                onClick={() => answer.mutate(choice.codes)}
              >
                {choice.label}
              </Button>
            ))}
          </div>
        )
      )}
      {answer.error && (
        <p role="alert" className="text-red-700">
          {answer.error.message || "That could not be saved. Try again in a moment."}
        </p>
      )}
    </div>
  )
}
