// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { SegmentedControl } from "@/components/settings/ui"
import type { UpdateAppointmentTypeRequest, WhereOffered } from "@/types/scheduling"
import { Varies } from "./Varies"

const WHERE_OPTIONS: { value: WhereOffered; label: string }[] = [
  { value: "in_person", label: "In person" },
  { value: "video", label: "Video" },
  { value: "either", label: "Either" },
]

/** "Where it happens" on a service: shows the choice at once, and the saved one again if the save fails. */
export function ServiceWhere({
  saved,
  onChange,
}: {
  /** `null` when clinicians' copies of the service differ. */
  saved: WhereOffered | null
  /** Resolves false when the save failed. */
  onChange: (patch: UpdateAppointmentTypeRequest) => Promise<boolean>
}) {
  const [chosen, setChosen] = useState<WhereOffered | null>(null)
  if (chosen !== null && chosen === saved) setChosen(null)
  const value = chosen ?? saved

  function choose(next: WhereOffered) {
    if (next === value) return
    setChosen(next)
    void onChange({ where_offered: next }).then((ok) => {
      if (!ok) setChosen((cur) => (cur === next ? null : cur))
    })
  }

  return (
    <div className="grid gap-1">
      <span className="text-[12.5px] font-semibold text-foreground">
        Where it happens{value === null && <Varies />}
      </span>
      <SegmentedControl label="Where it happens" value={value} onChange={choose} options={WHERE_OPTIONS} />
    </div>
  )
}
