// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { WeekClinician } from "@/types/availability"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"

const MINE = "mine"

interface WhoseWeekMenuProps {
  colleagues: WeekClinician[]
  userId: string | null
  onChange: (userId: string | null) => void
}

/** An owner's or admin's choice of whose week the page shows: their own, then each colleague. */
export function WhoseWeekMenu({ colleagues, userId, onChange }: WhoseWeekMenuProps) {
  return (
    <div className="flex flex-wrap items-center gap-3">
      <Label htmlFor="whose-week">Whose week</Label>
      <Select value={userId ?? MINE} onValueChange={(value) => onChange(value === MINE ? null : value)}>
        <SelectTrigger id="whose-week" className="w-64">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={MINE}>Mine</SelectItem>
          {colleagues.map((c) => (
            <SelectItem key={c.user_id} value={c.user_id}>
              {c.name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  )
}
