// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { use } from "react"

import { GroupNotesReview } from "@/components/groups/GroupNotesReview"

export default function GroupNotesReviewPage({ params }: { params: Promise<{ id: string; sid: string }> }) {
  const { id, sid } = use(params)
  return <GroupNotesReview groupId={id} sessionId={sid} />
}
