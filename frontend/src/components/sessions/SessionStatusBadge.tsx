// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * SessionStatusBadge Component
 *
 * Display session status with color-coded badges and auto-polling for processing status.
 * Automatically refetches session data every 5 seconds when status is "processing".
 */

"use client"

import { Loader2, CheckCircle, AlertCircle, Clock, FileText } from "lucide-react"
import { formatDate } from "@/lib/dates"
import { cn } from "@/lib/utils"
import { useSession } from "@/hooks/useSessions"
import type { SessionStatus } from "@/types/sessions"
import { useSessionWords } from "@/hooks/usePeopleTerm"

export interface SessionStatusBadgeProps {
  status: SessionStatus
  sessionId: string
  timestamp?: string | null
  className?: string
  /** False when the session's note is never signed, so it is not "ready to sign". */
  signable?: boolean
}

const statusConfig: Record<string, { label: string; className: string; icon: typeof Clock; animate?: boolean }> = {
  scheduled: {
    label: "Scheduled",
    className: "bg-blue-100 text-blue-700 border-blue-200",
    icon: Clock,
  },
  in_progress: {
    label: "In Progress",
    className: "bg-primary-100 text-primary-700 border-primary-200",
    icon: Loader2,
    animate: true,
  },
  recording_complete: {
    label: "Drafting note",
    className: "bg-neutral-100 text-neutral-700 border-neutral-200",
    icon: FileText,
  },
  cancelled: {
    label: "Cancelled",
    className: "bg-neutral-100 text-neutral-500 border-neutral-200",
    icon: AlertCircle,
  },
  queued: {
    label: "Drafting note",
    className: "bg-neutral-100 text-neutral-700 border-neutral-200",
    icon: Clock,
  },
  transcribing: {
    label: "Drafting note",
    className: "bg-neutral-100 text-neutral-700 border-neutral-200",
    icon: Clock,
  },
  processing: {
    label: "Drafting note",
    className: "bg-primary-100 text-primary-700 border-primary-200",
    icon: Loader2,
    animate: true,
  },
  pending_review: {
    label: "Ready to sign",
    className: "bg-amber-100 text-amber-700 border-amber-200",
    icon: FileText,
  },
  finalized: {
    label: "Signed",
    className: "bg-secondary-100 text-secondary-700 border-secondary-200",
    icon: CheckCircle,
  },
  failed: {
    label: "Draft failed",
    className: "bg-red-100 text-red-700 border-red-200",
    icon: AlertCircle,
  },
  imported: {
    label: "Imported",
    className: "bg-neutral-100 text-neutral-700 border-neutral-200",
    icon: FileText,
  },
}

export function SessionStatusBadge({
  status,
  sessionId,
  timestamp,
  className,
  signable = true,
}: SessionStatusBadgeProps) {
  const visit = useSessionWords()
  // Auto-poll when status is "processing"
  const { data: session } = useSession(
    sessionId,
    undefined,
    { enabled: status === "processing" },
    status === "processing" ? 5000 : false,
  )

  // Use updated status from polling if available
  const currentStatus = session?.status ?? status
  const config = (!signable && currentStatus === "pending_review"
    ? { ...statusConfig.pending_review, label: "Ready" }
    : statusConfig[currentStatus]) ?? {
    label: currentStatus,
    className: "bg-neutral-100 text-neutral-600 border-neutral-200",
    icon: Clock,
  }
  const Icon = config.icon

  return (
    <div
      className={cn(
        "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-sm font-medium border",
        config.className,
        currentStatus === "processing" && "animate-pulse",
        className
      )}
      role="status"
      aria-label={`${visit.One} status: ${config.label}`}
    >
      <Icon
        className={cn(
          "w-4 h-4",
          "animate" in config && config.animate && "animate-spin"
        )}
        aria-hidden="true"
      />
      <span>{config.label}</span>
      {currentStatus === "finalized" && timestamp && (
        <span className="text-xs opacity-75">
          • {formatDate(timestamp, { month: "short", day: "numeric" }, "en-US")}
        </span>
      )}
    </div>
  )
}
