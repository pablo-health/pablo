// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { use } from "react"
import { GroupHome } from "@/components/groups/GroupHome"
import { useGroup } from "@/hooks/useGroups"

export default function GroupPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params)
  const { data: group, isLoading, error } = useGroup(id)

  if (isLoading) {
    return <div className="card py-12 text-center text-neutral-500">Loading the group...</div>
  }
  if (error || !group) {
    return <div className="card py-12 text-center text-red-600">The group could not be loaded.</div>
  }
  return <GroupHome group={group} />
}
