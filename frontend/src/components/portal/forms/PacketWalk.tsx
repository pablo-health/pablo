// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The walk through one form's questions, with no network of its own.
 *
 * Whoever draws it hands in how an answer is saved and how the form is sent:
 * `PacketFlow` passes the portal's routes, and a practice previewing a draft
 * passes nothing that writes. Where the walk stands, which questions a rule
 * shows and what the review screen lists are decided here, the same for
 * both, so a preview is the form the client would walk.
 *
 * **A form's sections are its parts.** A section heading is not a screen of
 * its own; its title sits above every question in its part, with a count
 * kept to that part. Nor is a block of instructions with a question after
 * it in the same part: it sits above that question. See `./parts`.
 *
 * **Save on Continue, never on a timer.** One save per press, and the press
 * is what advances. Back saves nothing — stepping back to re-read is not
 * answering, and a save on the way out would send a half-typed answer.
 *
 * **Nothing here decides whether the form is finished.** Sending is offered
 * from the review screen whatever the answers look like; the server refuses
 * an unfinished form and names what is outstanding.
 *
 * **A form sent back shows only what was asked about.** When a `correction`
 * is handed in, the walk is the questions it names and nothing else.
 */

"use client"

import { useCallback, useMemo, useRef, useState } from "react"
import {
  PatientIntakeError,
  type IntakeArtifact,
  type IntakeAssignmentItem,
  type IntakeCorrection,
  type IntakeForm,
  type IntakeReceipt,
} from "@/lib/api/patientIntake"
import { evaluate, ruleOf, type VisibilityMap } from "@/lib/intake/visibility"
import { RATE_LIMITED, SAVE_FAILED, SUBMIT_FAILED } from "./formsCopy"
import { FormsAlreadySent } from "./FormsNotice"
import { ItemScreen } from "./ItemScreen"
import { narrowParts, notesFor, partsOf, placeOf } from "./parts"
import { ReceiptScreen } from "./ReceiptScreen"
import { rendererFor } from "./renderers/registry"
import type { AnswerValue, ReadOnlySource } from "./renderers/types"
import { ReviewScreen } from "./ReviewScreen"

type Screen =
  | { kind: "item"; index: number }
  | { kind: "review" }
  | { kind: "receipt"; receipt: IntakeReceipt }
  | { kind: "closed" }

/**
 * What a preview changes about the walk. Nothing in it writes.
 *
 * A question `offline` names is one whose renderer would call a route of its
 * own (signing, uploading): it is drawn read-only from `readOnly`, with the
 * sentence `offline` returns beneath it.
 */
export interface WalkPreview {
  readOnly: ReadOnlySource
  offline: (item: IntakeAssignmentItem) => string | null
  /** What the inert send button says. */
  sendOff: string
}

export interface PacketWalkProps {
  items: IntakeAssignmentItem[]
  artifacts: IntakeArtifact[]
  correction: IntakeCorrection | null
  /** Item ids still outstanding, in form order: the walk opens at the first. */
  outstanding: string[]
  form: IntakeForm | null
  assignmentId: string
  sessionToken: string
  onSessionLost: () => void
  onClose: () => void
  /** Raised after a renderer wrote through a route of its own. */
  onWrote: () => void
  save: (item: IntakeAssignmentItem, value: AnswerValue) => Promise<unknown>
  saving: boolean
  submit: () => Promise<IntakeReceipt>
  submitting: boolean
  /** The visibility seam, so a test can pin the walk against an answer. */
  visibility?: VisibilityMap
  preview?: WalkPreview
}

export function PacketWalk({
  items: given,
  artifacts,
  correction,
  outstanding,
  form,
  assignmentId,
  sessionToken,
  onSessionLost,
  onClose,
  onWrote,
  save,
  saving,
  submit,
  submitting: submitPending,
  visibility = evaluate,
  preview,
}: PacketWalkProps) {
  // Null until the patient navigates. Where the walk STARTS is derived from
  // `outstanding` rather than copied into state, so a refetch needs no
  // effect to re-seed it.
  const [screen, setScreen] = useState<Screen | null>(null)
  // Only what the patient changed in this sitting, over the saved answers.
  const [edits, setEdits] = useState<Record<string, AnswerValue>>({})
  const [error, setError] = useState<string | null>(null)
  // Set synchronously, unlike the mutation's own pending flag: two clicks
  // landing in one React batch would both read the old state and both POST.
  const submitting = useRef(false)

  // Sorted before anything reads a rule: a rule may only look backwards, so
  // "earlier on the form" has to mean this order.
  const ordered = useMemo(
    () => [...given].sort((a, b) => a.position - b.position),
    [given],
  )

  // This sitting's edits over what is saved, so a rule takes effect on the
  // next press rather than after a round trip this walk does not make.
  const answers = useMemo(
    () => Object.fromEntries(ordered.map((item) => [item.key, edits[item.id] ?? item.value])),
    [ordered, edits],
  )

  /**
   * The questions this patient is shown, in parts.
   *
   * A form sent back narrows it once more, after the rules rather than
   * instead of them, so a reopened question a rule has since hidden stays
   * hidden; parts are read off the whole visible form first, so a question
   * sent back still carries the name of its part.
   */
  const parts = useMemo(() => {
    const shown = visibility(
      ordered.map((item) => ({
        key: item.key,
        rule: ruleOf(item.config),
        instrumentItems: measureSize(item, form),
      })),
      answers,
    )
    const walked = partsOf(ordered.filter((item) => shown[item.key]))
    if (correction === null) return walked
    return narrowParts(walked, (item) => correction.item_ids.includes(item.id))
  }, [ordered, answers, correction, form, visibility])

  // The screens, in order. A section is never one.
  const items = useMemo(() => parts.flatMap((part) => part.screens), [parts])

  const values = useMemo(
    () =>
      Object.fromEntries(
        items.map((item) => [item.id, edits[item.id] ?? item.value]),
      ) as Record<string, AnswerValue | null>,
    [items, edits],
  )

  /**
   * A renderer wrote something through a route of its own.
   *
   * Pinning the screen first stops the re-read moving the patient: a write
   * that settles the last outstanding question would otherwise resume the
   * walk at the review screen before the signature it took had been shown.
   */
  const pinAndReread = useCallback(
    (index: number) => {
      setScreen({ kind: "item", index })
      onWrote()
    },
    [onWrote],
  )

  const handleFailure = useCallback(
    (raised: unknown, fallback: string) => {
      if (!(raised instanceof PatientIntakeError)) {
        setError(fallback)
        return
      }
      if (raised.kind === "expired") {
        onSessionLost()
        return
      }
      if (raised.kind === "closed") {
        setScreen({ kind: "closed" })
        return
      }
      if (raised.kind === "rate_limited") {
        setError(RATE_LIMITED)
        return
      }
      setError(raised.serverMessage ?? fallback)
    },
    [onSessionLost],
  )

  const current = screen ?? resumeAt(items, outstanding)

  async function advanceFrom(index: number) {
    const item = items[index]
    const value = values[item.id] ?? null
    setError(null)

    // A paragraph, a question this portal cannot ask yet, a renderer that
    // writes for itself, or an optional question nobody touched: nothing the
    // save route would accept, so the press only moves.
    const skip = !rendererFor(item.item_type).answerable || (value === null && !item.required)
    if (!skip) {
      try {
        await save(item, value ?? {})
      } catch (raised: unknown) {
        handleFailure(raised, SAVE_FAILED)
        return
      }
    }
    setScreen(index + 1 < items.length ? { kind: "item", index: index + 1 } : { kind: "review" })
  }

  function handleSubmit() {
    if (submitting.current) return
    submitting.current = true
    setError(null)
    submit().then(
      (receipt) => setScreen({ kind: "receipt", receipt }),
      (raised: unknown) => {
        handleFailure(raised, SUBMIT_FAILED)
        // Only a failure reopens the button: a retry after a 200 would be a
        // second form with no second set of answers behind it.
        submitting.current = false
      },
    )
  }

  if (current.kind === "closed") return <FormsAlreadySent onClose={onClose} />

  if (current.kind === "receipt") {
    return <ReceiptScreen receipt={current.receipt} onClose={onClose} />
  }

  if (current.kind === "review") {
    return (
      <ReviewScreen
        parts={parts}
        values={values}
        form={form}
        sessionToken={sessionToken}
        correction={correction}
        onEdit={(itemId) => {
          const index = items.findIndex((item) => item.id === itemId)
          if (index >= 0) setScreen({ kind: "item", index })
        }}
        onBack={
          items.length === 0
            ? null
            : () => setScreen({ kind: "item", index: items.length - 1 })
        }
        onSubmit={handleSubmit}
        submitting={submitPending}
        error={error}
        sendOff={preview?.sendOff}
      />
    )
  }

  const item = items[current.index]
  const offline = preview?.offline(item) ?? null

  return (
    <ItemScreen
      item={item}
      value={values[item.id] ?? null}
      onChange={(value) => setEdits((prev) => ({ ...prev, [item.id]: value }))}
      form={form}
      assignmentId={assignmentId}
      sessionToken={sessionToken}
      artifacts={artifacts.filter((row) => row.item_id === item.id)}
      onWrote={() => pinAndReread(current.index)}
      onSessionLost={onSessionLost}
      onBack={
        current.index === 0
          ? null
          : () => {
              setError(null)
              setScreen({ kind: "item", index: current.index - 1 })
            }
      }
      onContinue={() => void advanceFrom(current.index)}
      saving={saving}
      error={error}
      place={placeOf(parts, item)}
      notes={notesFor(parts, item)}
      offline={offline === null || preview === undefined ? null : { readOnly: preview.readOnly, note: offline }}
    />
  )
}

/**
 * How many items the measure this question asks has, or null.
 *
 * Null for every question that is not a measure, and for a measure this
 * deployment did not send the wording for — which is the same answer,
 * because a rule about a score cannot be settled without knowing when the
 * score is finished, and a measure nobody can be shown will never finish.
 */
export function measureSize(item: IntakeAssignmentItem, form: IntakeForm | null): number | null {
  if (item.item_type !== "instrument" || form === null) return null
  const code = item.config.code
  if (typeof code !== "string") return null
  const instrument = form.instruments.find((candidate) => candidate.code === code)
  return instrument === undefined ? null : Object.keys(instrument.items).length
}

/**
 * Where to land when a form is opened: the first id called outstanding, or
 * the review screen when nothing is. An id naming a hidden question means
 * browser and server disagree about the rules, and the walk starts at the
 * beginning rather than erroring; the server is what refuses an unfinished
 * form.
 */
function resumeAt(items: IntakeAssignmentItem[], missing: string[]): Screen {
  if (missing.length === 0 || items.length === 0) return { kind: "review" }
  const index = items.findIndex((item) => item.id === missing[0])
  return { kind: "item", index: index < 0 ? 0 : index }
}
