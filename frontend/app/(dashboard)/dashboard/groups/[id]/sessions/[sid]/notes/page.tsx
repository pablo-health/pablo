// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { use } from "react"

import { GroupNotesEntry } from "@/components/groups/GroupNotesEntry"

export default function GroupNotesPage({ params }: { params: Promise<{ id: string; sid: string }> }) {
  const { id, sid } = use(params)
  return <GroupNotesEntry groupId={id} sessionId={sid} />
}
