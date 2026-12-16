// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * After a group meeting ends: the shared summary, then three short lines for
 * each member who came. Typed or dictated with the device's own dictation.
 * Each block saves when focus leaves it, and Review and sign saves the rest.
 */

"use client"

import Link from "next/link"
import { useRouter } from "next/navigation"
import { useRef, useState } from "react"

import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { PabloSpinner } from "@/components/ui/PabloSpinner"
import { Textarea } from "@/components/ui/textarea"
import { useChangeGroupNotes, useGroupNotes } from "@/hooks/useGroupNotes"
import { useGroupSession } from "@/hooks/useGroupSession"
import type { GroupNotes, MemberLines, MemberNote } from "@/lib/api/groups"

export const SUMMARY_FIELDS = [
  { key: "topics", label: "Topics" },
  { key: "exercises", label: "Exercises" },
  { key: "plan", label: "Plan" },
] as const

export const MEMBER_FIELDS = [
  { key: "participation", label: "Took part" },
  { key: "response", label: "Response" },
  { key: "plan", label: "Plan" },
] as const

type Summary = Record<(typeof SUMMARY_FIELDS)[number]["key"], string>

const TALL = "min-h-11 px-5"

export const notesPath = (groupId: string, sessionId: string) =>
  `/dashboard/groups/${groupId}/sessions/${sessionId}/notes`

interface Props {
  groupId: string
  sessionId: string
}

export function GroupNotesEntry({ groupId, sessionId }: Props) {
  const { data: notes, isLoading, isError } = useGroupNotes(groupId, sessionId)
  const { data: run } = useGroupSession(groupId, sessionId)

  if (isLoading) return <PabloSpinner label="Loading the notes" />
  if (isError || !notes) return <p className="text-sm text-neutral-700">These notes could not be loaded.</p>
  return <Entry groupId={groupId} sessionId={sessionId} notes={notes} groupName={run?.group_name} />
}

const pick = <K extends string>(from: Record<K, string>, keys: readonly { key: K }[]) =>
  Object.fromEntries(keys.map(({ key }) => [key, from[key]])) as Record<K, string>

function Entry({ groupId, sessionId, notes, groupName }: Props & { notes: GroupNotes; groupName?: string }) {
  const router = useRouter()
  const change = useChangeGroupNotes(groupId, sessionId)
  const [summary, setSummary] = useState<Summary>(() => pick(notes.summary, SUMMARY_FIELDS))
  const [lines, setLines] = useState<Record<string, MemberLines>>(() =>
    Object.fromEntries(notes.members.map((m) => [m.patient_id, pick(m, MEMBER_FIELDS)])),
  )
  const optional = notes.note_shape === "summary_and_attendance"
  const summaryLocked = notes.summary.status === "signed"

  // Per block, what was last sent and its save: a blur save and Review share one PUT,
  // a block is sent only when it differs, and a block's saves go out in order.
  const sent = useRef<Record<string, { text: string; done: Promise<unknown> }>>({})
  const save = (block: string, now: object, loaded: object, send: () => Promise<unknown>) => {
    const text = JSON.stringify(now)
    const last = sent.current[block]
    if (text === (last?.text ?? JSON.stringify(loaded))) return last?.done ?? Promise.resolve()
    const done = last ? last.done.catch(() => {}).then(send) : send()
    sent.current[block] = { text, done }
    done.catch(() => {
      if (sent.current[block]?.done === done) sent.current[block] = last
    })
    return done
  }
  const saveSummary = async () => {
    if (summaryLocked) return
    await save("summary", summary, pick(notes.summary, SUMMARY_FIELDS), () =>
      change.mutateAsync({ kind: "summary", summary }),
    )
  }
  const saveMember = async (member: MemberNote) => {
    const typed = lines[member.patient_id]
    if (member.signed) return
    await save(member.patient_id, typed, pick(member, MEMBER_FIELDS), () =>
      change.mutateAsync({ kind: "member", patientId: member.patient_id, lines: typed }),
    )
  }

  // Not disabled while a save is pending: the blur save starts on mousedown and would eat the click.
  const [reviewing, setReviewing] = useState(false)
  const review = async () => {
    setReviewing(true)
    try {
      await saveSummary()
      for (const member of notes.members) await saveMember(member)
      router.push(`${notesPath(groupId, sessionId)}/review`)
    } catch {
      setReviewing(false)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-display font-semibold text-neutral-900">Notes</h1>
          {groupName && <p className="text-sm text-neutral-600 mt-1">{groupName}</p>}
        </div>
        <Button className={TALL} disabled={reviewing} onClick={() => void review()}>
          Review and sign
        </Button>
      </div>

      <Block
        title="Shared summary"
        hint="Every member's note carries this summary. Name no one in it."
        onLeave={() => void saveSummary().catch(() => {})}
      >
        {SUMMARY_FIELDS.map(({ key, label }) => (
          <Field
            key={key}
            id={`summary-${key}`}
            label={label}
            value={summary[key]}
            readOnly={summaryLocked}
            onChange={(value) => setSummary((prev) => ({ ...prev, [key]: value }))}
          />
        ))}
      </Block>

      {notes.members.map((member) => (
        <Block
          key={member.patient_id}
          title={member.name}
          hint={hintFor(member, optional)}
          onLeave={() => void saveMember(member).catch(() => {})}
        >
          {MEMBER_FIELDS.map(({ key, label }) => (
            <Field
              key={key}
              id={`${member.patient_id}-${key}`}
              label={`${label}, ${member.name}`}
              shownLabel={label}
              value={lines[member.patient_id][key]}
              readOnly={member.signed}
              onChange={(value) =>
                setLines((prev) => ({ ...prev, [member.patient_id]: { ...prev[member.patient_id], [key]: value } }))
              }
            />
          ))}
        </Block>
      ))}

      <p className="text-sm text-neutral-600">
        <Link href={`/dashboard/groups/${groupId}/sessions/${sessionId}`} className="underline">
          Back to attendance
        </Link>
      </p>
    </div>
  )
}

function hintFor(member: MemberNote, optional: boolean): string | undefined {
  if (member.signed) return "Signed and locked."
  const late = member.attendance === "late" ? "Arrived late. " : ""
  if (optional) return `${late}Optional. With no lines, the note records that they attended.`
  return late.trim() || undefined
}

function Block({
  title,
  hint,
  onLeave,
  children,
}: {
  title: string
  hint?: string
  onLeave: () => void
  children: React.ReactNode
}) {
  return (
    <section
      aria-label={title}
      className="card space-y-3 p-4"
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) onLeave()
      }}
    >
      <div>
        <h2 className="text-lg font-semibold text-neutral-900">{title}</h2>
        {hint && <p className="text-sm text-neutral-600">{hint}</p>}
      </div>
      <div className="grid gap-3 md:grid-cols-3">{children}</div>
    </section>
  )
}

function Field({
  id,
  label,
  shownLabel,
  value,
  readOnly,
  onChange,
}: {
  id: string
  label: string
  shownLabel?: string
  value: string
  readOnly: boolean
  onChange: (value: string) => void
}) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{shownLabel ?? label}</Label>
      <Textarea
        id={id}
        aria-label={label}
        rows={3}
        value={value}
        readOnly={readOnly}
        onChange={(e) => onChange(e.target.value)}
      />
    </div>
  )
}
