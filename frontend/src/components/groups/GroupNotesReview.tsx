// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Review and sign a group meeting's notes, read top to bottom: the shared
 * summary once, then each member's three lines in full. A ticked note is
 * signed; unticking holds it back until that signing is done. A name the
 * server's check found is highlighted with its two answers, and signing
 * waits for them.
 */

"use client"

import Link from "next/link"
import { useState } from "react"
import { Check, Lock } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { PabloSpinner } from "@/components/ui/PabloSpinner"
import { SignatureFields, toSigner, useSignerState } from "@/components/notes/signing/SigningDialogs"
import { useChangeGroupNotes, useGroupNotes, type NotesChange } from "@/hooks/useGroupNotes"
import { useGroupSession } from "@/hooks/useGroupSession"
import type { GroupNotes, MemberNote } from "@/lib/api/groups"
import { cn } from "@/lib/utils"
import { MEMBER_FIELDS, SUMMARY_FIELDS, notesPath } from "./GroupNotesEntry"
import { REPLACEMENT, replaceName, splitOnNames } from "./memberNames"

const TALL = "min-h-11 px-4"

interface Props {
  groupId: string
  sessionId: string
}

export function GroupNotesReview({ groupId, sessionId }: Props) {
  const { data: notes, isLoading, isError } = useGroupNotes(groupId, sessionId)
  const { data: run } = useGroupSession(groupId, sessionId)

  if (isLoading) return <PabloSpinner label="Loading the notes" />
  if (isError || !notes) return <p className="text-sm text-neutral-700">These notes could not be loaded.</p>
  return <Review groupId={groupId} sessionId={sessionId} notes={notes} groupName={run?.group_name} />
}

const hasLines = (m: MemberNote) => MEMBER_FIELDS.some(({ key }) => m[key].trim())

/** Why a member's note cannot be ticked yet, or null when it can. */
function notReady(member: MemberNote, optional: boolean): string | null {
  if (member.left_for_leader) return "Pablo left this note for you. Read the lines, then keep them as written."
  if (!optional && !hasLines(member)) return "No lines yet."
  return null
}

function Review({ groupId, sessionId, notes, groupName }: Props & { notes: GroupNotes; groupName?: string }) {
  const change = useChangeGroupNotes(groupId, sessionId)
  const signer = useSignerState()
  const [heldBack, setHeldBack] = useState<Set<string>>(new Set())
  const optional = notes.note_shape === "summary_and_attendance"
  const editPath = notesPath(groupId, sessionId)

  const open = notes.members.filter((m) => !m.signed)
  const ticked = open.filter((m) => !notReady(m, optional) && !heldBack.has(m.patient_id))
  const summary = notes.summary
  const summaryWritten = SUMMARY_FIELDS.some(({ key }) => summary[key].trim())
  const named = (members: MemberNote[]) => members.some((m) => m.names_found.length > 0)
  const summaryNamed = summary.names_found.length > 0
  // The chip reads every open name; signing waits only on the summary's and the ticked notes'.
  const anyNameOpen = summaryNamed || named(open)
  const signedCount = notes.members.filter((m) => m.signed).length

  const blocker = !summaryWritten
    ? "Write the shared summary to sign."
    : summaryNamed || named(ticked)
      ? "Answer each highlighted name to sign."
      : null

  const toggle = (patientId: string, on: boolean) =>
    setHeldBack((prev) => {
      const next = new Set(prev)
      if (on) next.delete(patientId)
      else next.add(patientId)
      return next
    })

  const replaceInSummary = (name: string) =>
    change.mutate({
      kind: "summary",
      summary: {
        topics: replaceName(summary.topics, name),
        exercises: replaceName(summary.exercises, name),
        plan: replaceName(summary.plan, name),
      },
    })

  const sign = () => {
    const fields = toSigner(signer.name, signer.credentials)
    change.mutate(
      { kind: "sign", patientIds: ticked.map((m) => m.patient_id), signer: fields },
      {
        onSuccess: () => {
          signer.remember(fields)
          setHeldBack(new Set())
        },
      },
    )
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-display font-semibold text-neutral-900">Review and sign</h1>
        {groupName && <p className="text-sm text-neutral-600 mt-1">{groupName}</p>}
      </div>

      {signedCount > 0 && (
        <p role="status" className="text-sm text-neutral-800">
          {signedCount} of {notes.members.length} notes signed and locked.
        </p>
      )}

      <section aria-label="Shared summary" className="card space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-lg font-semibold text-neutral-900">Shared summary</h2>
          <NoNameChip checked={summaryWritten && !anyNameOpen} />
        </div>
        {SUMMARY_FIELDS.map(({ key, label }) => (
          <Line key={key} label={label} text={summary[key]} names={summary.names_found} />
        ))}
        {summary.names_found.map((name) => (
          <div key={name} className="flex flex-wrap items-center gap-2 rounded-md bg-amber-50 p-2 text-sm">
            <span>
              <mark className="bg-amber-200">{name}</mark> is a member&apos;s name.
            </span>
            <Button
              variant="outline"
              className={TALL}
              disabled={change.isPending}
              onClick={() => replaceInSummary(name)}
            >
              Replace with &ldquo;{REPLACEMENT}&rdquo;
            </Button>
          </div>
        ))}
        {summary.status !== "signed" && (
          <Link href={editPath} className="inline-block text-sm underline">
            Edit the summary
          </Link>
        )}
      </section>

      <ul className="space-y-3">
        {notes.members.map((member) => (
          <MemberRow
            key={member.patient_id}
            member={member}
            editPath={editPath}
            reason={member.signed ? null : notReady(member, optional)}
            ticked={ticked.includes(member)}
            busy={change.isPending}
            send={change.mutate}
            onTick={(on) => toggle(member.patient_id, on)}
          />
        ))}
      </ul>

      {open.length > 0 && (
        <section aria-label="Signature" className="card space-y-4 p-4">
          {signer.loaded && (
            <SignatureFields
              idPrefix="group-sign"
              name={signer.name}
              credentials={signer.credentials}
              onNameChange={signer.setName}
              onCredentialsChange={signer.setCredentials}
            />
          )}
          {blocker && <p className="text-sm text-neutral-700">{blocker}</p>}
          <Button
            className={cn(TALL, "bg-secondary-600 hover:bg-secondary-700 text-white")}
            disabled={
              ticked.length === 0 || !!blocker || !signer.loaded || !signer.name.trim() || change.isPending
            }
            onClick={sign}
          >
            <Lock className="mr-2 h-4 w-4" />
            Sign and lock {ticked.length} {ticked.length === 1 ? "note" : "notes"}
          </Button>
        </section>
      )}
    </div>
  )
}

/** The name check's result on the summary: checked only while no name is open anywhere. */
function NoNameChip({ checked }: { checked: boolean }) {
  return (
    <span
      role="status"
      aria-label={checked ? "No member is named: checked" : "No member is named: not yet"}
      className={cn(
        "inline-flex items-center gap-1 rounded-full border px-3 py-1 text-sm",
        checked ? "border-secondary-600 text-secondary-700" : "border-neutral-300 text-neutral-600",
      )}
    >
      {checked && <Check className="h-4 w-4" aria-hidden />}
      No member is named
    </span>
  )
}

function Line({ label, text, names }: { label: string; text: string; names: string[] }) {
  return (
    <div className="text-sm">
      <p className="font-medium text-neutral-700">{label}</p>
      <p className="whitespace-pre-wrap text-neutral-900">
        {text.trim()
          ? splitOnNames(text, names).map((piece, i) =>
              piece.name ? (
                <mark key={i} className="bg-amber-200">
                  {piece.text}
                </mark>
              ) : (
                piece.text
              ),
            )
          : "—"}
      </p>
    </div>
  )
}

function MemberRow({
  member,
  editPath,
  reason,
  ticked,
  busy,
  send,
  onTick,
}: {
  member: MemberNote
  editPath: string
  reason: string | null
  ticked: boolean
  busy: boolean
  send: (change: NotesChange) => void
  onTick: (on: boolean) => void
}) {
  const lines = { participation: member.participation, response: member.response, plan: member.plan }
  const tickId = `sign-${member.patient_id}`
  return (
    <li
      aria-label={member.name}
      className={cn("card space-y-3 p-4", member.names_found.length > 0 && "border-amber-300")}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        {member.signed ? (
          <p className="flex min-h-11 items-center gap-2 font-medium text-neutral-900">
            {member.name}
            <span className="text-sm font-normal text-neutral-600">Signed and locked</span>
          </p>
        ) : (
          <label htmlFor={tickId} className="flex min-h-11 cursor-pointer items-center gap-3 font-medium">
            <Checkbox
              id={tickId}
              className="h-5 w-5"
              checked={ticked}
              disabled={!!reason}
              onCheckedChange={(state) => onTick(state === true)}
              aria-label={`Sign ${member.name}'s note`}
            />
            {member.name}
          </label>
        )}
        {/* Signed only: a draft's own page saves edits this flow never reads. */}
        {member.signed && member.note_id && (
          <Button asChild variant="outline" className={TALL}>
            <Link href={`/dashboard/patients/${member.patient_id}/notes/${member.note_id}`}>Open note</Link>
          </Button>
        )}
      </div>

      {MEMBER_FIELDS.map(({ key, label }) => (
        <Line key={key} label={label} text={member[key]} names={member.names_found} />
      ))}
      <p className="text-sm text-neutral-600">Goes to {member.name}&apos;s chart.</p>

      {member.names_found.map((name) => (
        <div key={name} className="flex flex-wrap items-center gap-2 rounded-md bg-amber-50 p-2 text-sm">
          <span>
            <mark className="bg-amber-200">{name}</mark> is another member&apos;s name.
          </span>
          <Button
            variant="outline"
            className={TALL}
            disabled={busy}
            onClick={() =>
              send({ kind: "name", patientId: member.patient_id, name, resolution: "replace" })
            }
          >
            Replace with &ldquo;{REPLACEMENT}&rdquo;
          </Button>
          <Button
            variant="outline"
            className={TALL}
            disabled={busy}
            onClick={() =>
              send({ kind: "name", patientId: member.patient_id, name, resolution: "different_person" })
            }
          >
            Different person
          </Button>
        </div>
      ))}

      {reason && (
        <div className="flex flex-wrap items-center gap-2 text-sm text-neutral-700">
          <span>{reason}</span>
          {member.left_for_leader && (
            <Button
              variant="outline"
              className={TALL}
              disabled={busy}
              onClick={() =>
                send({ kind: "member", patientId: member.patient_id, lines, asWritten: true })
              }
            >
              Keep as written
            </Button>
          )}
          <Link href={editPath} className="underline">
            Edit lines
          </Link>
        </div>
      )}
    </li>
  )
}
