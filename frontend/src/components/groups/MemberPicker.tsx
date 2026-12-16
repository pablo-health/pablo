// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Find a client by name and add them with one tap. When the group is full the
 * button says "Add to waitlist", because that is where the server puts them.
 * Nothing is read until a name is typed: reading the client list records a view.
 */

"use client"

import { useEffect, useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { usePatientList } from "@/hooks/usePatients"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"

export interface PickedMember {
  id: string
  name: string
}

const SEARCH_DELAY_MS = 250

export function MemberPicker({
  full,
  exclude,
  busy = false,
  onAdd,
}: {
  full: boolean
  /** Clients already in the group or on its waitlist. */
  exclude: string[]
  busy?: boolean
  onAdd: (member: PickedMember) => void
}) {
  const people = usePeopleTerm()
  const [query, setQuery] = useState("")
  const [search, setSearch] = useState("")

  useEffect(() => {
    const timer = setTimeout(() => setSearch(query.trim()), SEARCH_DELAY_MS)
    return () => clearTimeout(timer)
  }, [query])

  const { data } = usePatientList({ page_size: 20, search }, undefined, {
    enabled: search.length > 0,
  })
  const matches = search ? (data?.data ?? []).filter((p) => !exclude.includes(p.id)) : []

  return (
    <div className="space-y-2">
      <Label htmlFor="group-member-search">Add members</Label>
      <Input
        id="group-member-search"
        autoComplete="off"
        placeholder={`Search ${people.many}`}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {matches.length > 0 && (
        <ul aria-label={people.Many} className="divide-y divide-border rounded-md border border-border">
          {matches.map((p) => {
            const name = `${p.first_name} ${p.last_name}`.trim()
            return (
              <li key={p.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <span className="text-sm text-neutral-900">{name}</span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  aria-label={`${full ? "Add to waitlist" : "Add"}: ${name}`}
                  onClick={() => onAdd({ id: p.id, name })}
                >
                  {full ? "Add to waitlist" : "Add"}
                </Button>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
