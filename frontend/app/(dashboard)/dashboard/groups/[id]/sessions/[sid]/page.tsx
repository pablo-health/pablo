// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { use } from "react"

import { GroupSessionRun } from "@/components/groups/GroupSessionRun"

export default function GroupSessionPage({
  params,
}: {
  params: Promise<{ id: string; sid: string }>
}) {
  const { id, sid } = use(params)
  return <GroupSessionRun groupId={id} sessionId={sid} />
}
