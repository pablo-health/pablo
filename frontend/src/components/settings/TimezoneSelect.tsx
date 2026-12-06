// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { timezoneOptions } from "@/components/calendar/connect/hoursCapture"

interface TimezoneSelectProps {
  id: string
  value: string
  onChange: (zone: string) => void
  disabled?: boolean
}

/** The IANA time zone picker. Label it with a `<Label htmlFor={id}>`. */
export function TimezoneSelect({ id, value, onChange, disabled }: TimezoneSelectProps) {
  return (
    <Select value={value} onValueChange={onChange} disabled={disabled}>
      <SelectTrigger id={id} className="w-72">
        <SelectValue />
      </SelectTrigger>
      <SelectContent className="max-h-72">
        {timezoneOptions(value).map((zone) => (
          <SelectItem key={zone} value={zone}>
            {zone.replace(/_/g, " ")}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
