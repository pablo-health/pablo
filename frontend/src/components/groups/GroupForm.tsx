// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Set up a group, or edit one: seven fields, and only the name and the weekly
 * time have no default. The fee starts at the clinician's group visit fee, the
 * one the server would pick, and what the field shows is what is saved.
 * Setting up also takes members, placed in the order they were added.
 */

"use client"

import { useState } from "react"
import { X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useAppointmentTypes } from "@/hooks/useAppointmentTypes"
import { centsToDollars, dollarsToCents } from "@/lib/money"
import { cn } from "@/lib/utils"
import type { Group, GroupFields, GroupKind, GroupPlace } from "@/types/groups"
import { KINDS, WEEKDAYS } from "./groupCopy"
import { MemberPicker, type PickedMember } from "./MemberPicker"
import { useSessionWords } from "@/hooks/usePeopleTerm"

const GROUP_SERVICE_CODE = "90853"

/** Cents from what was typed; an empty field is no fee. Null when it is not an amount. */
export function feeFromInput(text: string): number | null {
  if (/^\s*\$?\s*0*(\.0*)?\s*$/.test(text)) return 0
  return dollarsToCents(text)
}

function Choice<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T
  options: { value: T; label: string }[]
  onChange: (value: T) => void
  label: string
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex flex-wrap gap-2">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          onClick={() => onChange(o.value)}
          className={cn(
            "min-h-11 rounded-md border px-4 text-sm font-medium",
            value === o.value
              ? "border-primary-800 bg-primary-50 text-primary-800"
              : "border-border bg-white text-neutral-700 hover:bg-neutral-50",
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}

export function GroupForm({
  group,
  saving,
  submitLabel,
  onSubmit,
  onCancel,
}: {
  /** The group being edited; setting up a new one passes none and gets the members section. */
  group?: Group
  saving: boolean
  submitLabel: string
  onSubmit: (fields: GroupFields, members: PickedMember[]) => void
  onCancel?: () => void
}) {
  const { data: types } = useAppointmentTypes()
  const visit = useSessionWords()
  const [name, setName] = useState(group?.name ?? "")
  const [kind, setKind] = useState<GroupKind>(group?.kind ?? "therapy")
  const [weekday, setWeekday] = useState(group ? String(group.weekday) : "")
  const [startTime, setStartTime] = useState(group?.start_time.slice(0, 5) ?? "")
  const [duration, setDuration] = useState(String(group?.duration_minutes ?? 90))
  const [place, setPlace] = useState<GroupPlace>(group?.place ?? "in_person")
  const [room, setRoom] = useState(group?.room ?? "")
  const [videoLink, setVideoLink] = useState(group?.video_link ?? "")
  const [capacity, setCapacity] = useState(String(group?.capacity ?? 8))
  // Null until typed in, so the default can arrive after the visit types load.
  const [feeText, setFeeText] = useState<string | null>(
    group ? centsToDollars(group.fee_cents) : null,
  )
  const [members, setMembers] = useState<PickedMember[]>([])

  const groupType = types?.data
    .filter((t) => t.cpt === GROUP_SERVICE_CODE && t.default_fee_cents !== null)
    .sort((a, b) => a.name.localeCompare(b.name))[0]
  const fee = feeText ?? centsToDollars(groupType?.default_fee_cents ?? 0)

  const size = Number(capacity)
  const minutes = Number(duration)
  const feeCents = feeFromInput(fee)
  const valid =
    name.trim() !== "" &&
    weekday !== "" &&
    startTime !== "" &&
    Number.isInteger(size) &&
    size >= 1 &&
    size <= 200 &&
    Number.isInteger(minutes) &&
    minutes >= 5 &&
    minutes <= 600 &&
    feeCents !== null

  function submit(e: React.FormEvent) {
    e.preventDefault()
    if (!valid) return
    onSubmit(
      {
        name: name.trim(),
        kind,
        weekday: Number(weekday),
        start_time: `${startTime}:00`,
        duration_minutes: minutes,
        place,
        capacity: size,
        fee_cents: feeCents,
        room: place === "in_person" ? room.trim() || null : null,
        video_link: place === "video" ? videoLink.trim() || null : null,
      },
      members,
    )
  }

  return (
    <form onSubmit={submit} className="card space-y-6" aria-label="Group details">
      <div className="space-y-1">
        <Label htmlFor="group-name">Name</Label>
        <Input
          id="group-name"
          value={name}
          maxLength={200}
          placeholder="Tuesday evening recovery group"
          onChange={(e) => setName(e.target.value)}
        />
      </div>

      <div className="space-y-2">
        <Label>Kind</Label>
        <Choice label="Kind" value={kind} options={KINDS} onChange={setKind} />
        <p className="text-sm text-neutral-600" data-testid="group-kind-notes">
          {KINDS.find((k) => k.value === kind)?.notes}
        </p>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <div className="space-y-1">
          <Label htmlFor="group-weekday">Every</Label>
          <select
            id="group-weekday"
            value={weekday}
            onChange={(e) => setWeekday(e.target.value)}
            className="h-9 w-full rounded-md border border-input bg-white px-3 text-sm"
          >
            <option value="">Choose a day</option>
            {WEEKDAYS.map((day, i) => (
              <option key={day} value={i}>
                {day}
              </option>
            ))}
          </select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="group-time">At</Label>
          <Input
            id="group-time"
            type="time"
            value={startTime}
            onChange={(e) => setStartTime(e.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="group-duration">Minutes</Label>
          <Input
            id="group-duration"
            type="number"
            min={5}
            max={600}
            value={duration}
            onChange={(e) => setDuration(e.target.value)}
          />
        </div>
      </div>

      <div className="space-y-2">
        <Label>Place</Label>
        <Choice
          label="Place"
          value={place}
          options={[
            { value: "in_person", label: "In person" },
            { value: "video", label: "Video" },
          ]}
          onChange={setPlace}
        />
        {place === "in_person" ? (
          <Input
            aria-label="Room"
            placeholder="Room (optional)"
            maxLength={200}
            value={room}
            onChange={(e) => setRoom(e.target.value)}
          />
        ) : (
          <Input
            aria-label="Video link"
            placeholder="Video link (optional)"
            maxLength={2000}
            value={videoLink}
            onChange={(e) => setVideoLink(e.target.value)}
          />
        )}
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1">
          <Label htmlFor="group-capacity">Size</Label>
          <Input
            id="group-capacity"
            type="number"
            min={1}
            max={200}
            value={capacity}
            onChange={(e) => setCapacity(e.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="group-fee">Fee per {visit.one}</Label>
          <Input
            id="group-fee"
            inputMode="decimal"
            value={fee}
            onChange={(e) => setFeeText(e.target.value)}
          />
        </div>
      </div>

      {!group && (
        <div className="space-y-3">
          {members.length > 0 && (
            <ol className="space-y-1" aria-label="Members">
              {members.map((m, i) => (
                <li key={m.id} className="flex items-center gap-2 text-sm" data-testid="group-pick">
                  <span className="text-neutral-900">{m.name}</span>
                  <span className="text-neutral-500">
                    {i < size ? "Member" : `Waitlist ${i - size + 1}`}
                  </span>
                  <button
                    type="button"
                    className="rounded p-0.5 text-neutral-500 hover:text-neutral-800"
                    aria-label={`Remove ${m.name}`}
                    onClick={() => setMembers(members.filter((x) => x.id !== m.id))}
                  >
                    <X className="h-3.5 w-3.5" aria-hidden />
                  </button>
                </li>
              ))}
            </ol>
          )}
          <MemberPicker
            full={members.length >= size}
            exclude={members.map((m) => m.id)}
            onAdd={(m) => setMembers([...members, m])}
          />
        </div>
      )}

      <div className="flex gap-3">
        <Button type="submit" size="lg" disabled={!valid || saving}>
          {submitLabel}
        </Button>
        {onCancel && (
          <Button type="button" size="lg" variant="outline" onClick={onCancel}>
            Cancel
          </Button>
        )}
      </div>
    </form>
  )
}
