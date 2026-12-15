// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Link from "next/link"
import type { SessionType } from "@/types/scheduling"

const SESSION_TYPES: { value: SessionType; label: string }[] = [
  { value: "individual", label: "Individual" },
  { value: "couples", label: "Couples" },
  { value: "group", label: "Group" },
]
export const SESSION_TYPE_LABELS: Record<string, string> = Object.fromEntries(
  SESSION_TYPES.map((s) => [s.value, s.label]),
)
// One appointment holds one person, so a couple is booked per person. A group
// meets as one session of its own, set up in Groups; "Group" stays only on an
// appointment booked that way before.
const SESSION_TYPE_HINTS: Record<string, string> = {
  couples: "Book the second person as their own appointment at this time.",
}

/** The session-type segmented control and the booking hint under it. */
export function SessionTypeField({
  sessionType,
  onChange,
}: {
  sessionType: string
  onChange: (value: SessionType) => void
}) {
  const hint = SESSION_TYPE_HINTS[sessionType]
  const options =
    sessionType === "group" ? SESSION_TYPES : SESSION_TYPES.filter((s) => s.value !== "group")
  return (
    <>
      <div
        className="inline-flex gap-0.5 rounded-[10px] border p-[3px]"
        role="radiogroup"
        // session-term-ok: the therapy format (individual, couples, group); "Appointment type" is another setting
        aria-label="Session type"
        style={{
          borderColor: "var(--ed-field-border)",
          backgroundColor: "var(--ed-field-bg)",
        }}
      >
        {options.map((s) => {
          const active = sessionType === s.value
          return (
            <button
              key={s.value}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => onChange(s.value)}
              className="cursor-pointer rounded-[7px] border-none px-4 py-[7px] text-[13.5px] font-semibold"
              style={{
                backgroundColor: active ? "var(--ed-cta-bg)" : "transparent",
                color: active ? "var(--ed-cta-fg)" : "var(--ed-ink-muted)",
              }}
            >
              {s.label}
            </button>
          )
        })}
      </div>
      <p className="mt-1.5 text-[12px]" style={{ color: "var(--ed-ink-soft)" }}>
        {hint ?? (
          <>
            For a group,{" "}
            <Link href="/dashboard/groups/new" className="underline underline-offset-2">
              set it up in Groups
            </Link>
            .
          </>
        )}
      </p>
    </>
  )
}
