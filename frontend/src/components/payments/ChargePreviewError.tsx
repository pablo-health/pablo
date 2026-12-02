// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { AlertCircle } from "lucide-react"
import { Button } from "@/components/ui/button"

/**
 * Stands in for a charge button when the charge preview failed: without it the
 * platform fee is unknown, so nothing may be charged until a retry succeeds.
 */
export function ChargePreviewError({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="space-y-2">
      <p role="alert" className="flex items-start gap-2 text-sm text-red-600">
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
        The charge details could not be loaded, so this card cannot be charged yet.
      </p>
      <Button variant="outline" size="sm" onClick={onRetry}>
        Try again
      </Button>
    </div>
  )
}
