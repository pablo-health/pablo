// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * One group's home: its members with their last marks, the waitlist in order,
 * anyone who left with notes still to sign, and past sessions. Every change answers with the whole group, so removing a
 * member shows the first waiting client moving up without a reload.
 */

"use client"

import Link from "next/link"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import {
  useAddGroupMember,
  useEndGroup,
  useRemoveGroupMember,
  useUpdateGroup,
} from "@/hooks/useGroups"
import { formatCents } from "@/lib/money"
import type { GroupDetail, GroupFields } from "@/types/groups"
import { AttendanceShapes } from "./AttendanceShapes"
import { GroupForm } from "./GroupForm"
import { kindLabel, weeklyTime } from "./groupCopy"
import { MemberPicker } from "./MemberPicker"
import { useSessionWords } from "@/hooks/usePeopleTerm"

/** Only the fields that changed, so an edit sends no more than it means. */
export function changedFields(group: GroupDetail, fields: GroupFields): Partial<GroupFields> {
  return Object.fromEntries(
    Object.entries(fields).filter(([key, value]) => group[key as keyof GroupFields] !== value),
  ) as Partial<GroupFields>
}

export function GroupHome({ group }: { group: GroupDetail }) {
  const visit = useSessionWords()
  const [editing, setEditing] = useState(false)
  const update = useUpdateGroup(group.id)
  const end = useEndGroup(group.id)
  const add = useAddGroupMember()
  const remove = useRemoveGroupMember(group.id)
  const active = group.status === "active"

  // The app's mutation cache already shows the server's reason for a failure.
  async function run(action: () => Promise<unknown>) {
    try {
      await action()
      return true
    } catch {
      return false
    }
  }

  // Removing promotes the first waiting client, so a wrong tap cannot simply be undone.
  function removeMember(patientId: string, name: string) {
    if (window.confirm(`Remove ${name} from ${group.name}?`)) {
      void run(() => remove.mutateAsync(patientId))
    }
  }

  async function save(fields: GroupFields) {
    const changes = changedFields(group, fields)
    if (await run(() => update.mutateAsync(changes))) setEditing(false)
  }

  if (editing) {
    return (
      <GroupForm
        group={group}
        saving={update.isPending}
        submitLabel="Save"
        onSubmit={save}
        onCancel={() => setEditing(false)}
      />
    )
  }

  const leaders = group.leaders.map((l) => l.name).filter(Boolean).join(", ")
  const place = group.place === "video" ? "Video" : group.room || "In person"

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h1 className="text-3xl font-display font-semibold text-neutral-900">{group.name}</h1>
          <p className="mt-1 text-sm text-neutral-600">
            {kindLabel(group.kind)} · {weeklyTime(group)} · {group.duration_minutes} minutes ·{" "}
            {place} · {formatCents(group.fee_cents)} {visit.aOne}
          </p>
          {leaders && <p className="text-sm text-neutral-600">Led by {leaders}</p>}
          {!active && <p className="mt-1 text-sm font-medium text-neutral-800">This group has ended.</p>}
        </div>
        {active && (
          <div className="flex gap-2">
            <Button variant="outline" onClick={() => setEditing(true)}>
              Edit group
            </Button>
            <Button
              variant="outline"
              disabled={end.isPending}
              onClick={() => {
                if (window.confirm(`End ${group.name}? It will have no more ${visit.many}.`)) {
                  void run(() => end.mutateAsync())
                }
              }}
            >
              End group
            </Button>
          </div>
        )}
      </div>

      <section className="card space-y-3" aria-labelledby="group-members">
        <h2 id="group-members" className="text-lg font-semibold text-neutral-900">
          Members ({group.active_count} of {group.capacity})
        </h2>
        {group.roster.length === 0 ? (
          <p className="text-sm text-neutral-600">No members yet.</p>
        ) : (
          <ul className="divide-y divide-border">
            {group.roster.map((m) => (
              <li
                key={m.patient_id}
                data-testid="roster-member"
                className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between"
              >
                <Link
                  href={`/dashboard/patients/${m.patient_id}`}
                  className="text-sm font-semibold text-neutral-900 hover:underline"
                >
                  {m.name}
                </Link>
                <div className="flex items-center gap-4">
                  <AttendanceShapes recent={m.recent} />
                  {active && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={remove.isPending}
                      aria-label={`Remove ${m.name}`}
                      onClick={() => removeMember(m.patient_id, m.name)}
                    >
                      Remove
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
        {active && (
          <MemberPicker
            full={group.active_count >= group.capacity}
            exclude={[...group.roster, ...group.waitlist].map((m) => m.patient_id)}
            busy={add.isPending}
            onAdd={(m) => void run(() => add.mutateAsync({ groupId: group.id, patientId: m.id }))}
          />
        )}
      </section>

      {group.waitlist.length > 0 && (
        <section className="card space-y-3" aria-labelledby="group-waitlist">
          <h2 id="group-waitlist" className="text-lg font-semibold text-neutral-900">
            Waitlist
          </h2>
          <ol className="divide-y divide-border">
            {group.waitlist.map((w) => (
              <li
                key={w.patient_id}
                data-testid="waitlist-member"
                className="flex items-center justify-between py-2 text-sm"
              >
                <span>
                  <span className="mr-2 text-neutral-500">{w.position}.</span>
                  <Link href={`/dashboard/patients/${w.patient_id}`} className="hover:underline">
                    {w.name}
                  </Link>
                </span>
                {active && (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={remove.isPending}
                    aria-label={`Remove ${w.name}`}
                    onClick={() => removeMember(w.patient_id, w.name)}
                  >
                    Remove
                  </Button>
                )}
              </li>
            ))}
          </ol>
        </section>
      )}

      {group.notes_to_sign.length > 0 && (
        <section className="card space-y-3" aria-labelledby="group-left">
          <h2 id="group-left" className="text-lg font-semibold text-neutral-900">
            Left, with notes to sign
          </h2>
          <ul className="divide-y divide-border">
            {group.notes_to_sign.map((m) => (
              <li key={m.patient_id} data-testid="left-member" className="py-2 text-sm">
                <Link href={`/dashboard/patients/${m.patient_id}`} className="font-semibold hover:underline">
                  {m.name}
                </Link>
                <p className="text-neutral-600">
                  The group&apos;s leaders keep access to this chart until the notes from{" "}
                  {m.meetings === 1 ? `1 ${visit.one}` : `${m.meetings} ${visit.many}`} are signed.
                </p>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="card space-y-3" aria-labelledby="group-past">
        <h2 id="group-past" className="text-lg font-semibold text-neutral-900">
          Past {visit.many}
        </h2>
        {group.past_sessions.length === 0 ? (
          <p className="text-sm text-neutral-600">No {visit.many} yet.</p>
        ) : (
          <ul className="space-y-1 text-sm text-neutral-800">
            {group.past_sessions.map((s) => (
              <li key={s.id}>
                {new Date(s.start_at).toLocaleDateString(undefined, {
                  weekday: "short",
                  month: "short",
                  day: "numeric",
                  year: "numeric",
                })}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
