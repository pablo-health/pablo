// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Set up a group, then add the chosen members in the order they were picked,
 * so the server fills the places first and the waitlist after. A member who
 * could not be added is named; the group's home is where to try again.
 */

"use client"

import { useRouter } from "next/navigation"
import { useState } from "react"
import { useToast } from "@/components/ui/Toast"
import { useAddGroupMember, useCreateGroup } from "@/hooks/useGroups"
import type { GroupFields } from "@/types/groups"
import { GroupForm } from "./GroupForm"
import type { PickedMember } from "./MemberPicker"

export function NewGroup() {
  const router = useRouter()
  const { showToast } = useToast()
  const create = useCreateGroup()
  const add = useAddGroupMember()
  const [saving, setSaving] = useState(false)

  async function submit(fields: GroupFields, members: PickedMember[]) {
    setSaving(true)
    let groupId: string
    try {
      groupId = (await create.mutateAsync(fields)).id
    } catch {
      showToast("The group didn't save. Try again.", "error")
      setSaving(false)
      return
    }
    const missed: string[] = []
    for (const m of members) {
      try {
        await add.mutateAsync({ groupId, patientId: m.id })
      } catch {
        missed.push(m.name)
      }
    }
    if (missed.length > 0) showToast(`Not added: ${missed.join(", ")}`, "error")
    router.push(`/dashboard/groups/${groupId}`)
  }

  return (
    <div className="space-y-6">
      <h1 className="text-3xl font-display font-semibold text-neutral-900">New group</h1>
      <GroupForm saving={saving} submitLabel="Set up group" onSubmit={submit} />
    </div>
  )
}
