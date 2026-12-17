// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { useState, type ReactNode } from "react"
import { Save, X } from "lucide-react"
import { cn } from "@/lib/utils"
import { Button } from "@/components/ui/button"
import type { NoteContent } from "@/types/sessions"

export type NoteSaveHandler = (editedNote: NoteContent) => void | Promise<void>

/**
 * Save a note editor's content, then close it: at once for a handler that
 * returns nothing, once its promise resolves otherwise. A refused save keeps
 * the editor open with the text; the failed mutation's toast says why.
 * `saving` is true while the promise is pending.
 */
export function useNoteSave(onSave: NoteSaveHandler | undefined) {
  const [saving, setSaving] = useState(false)

  const save = (edited: NoteContent, close: () => void) => {
    let pending: void | Promise<void>
    try {
      pending = onSave?.(edited)
    } catch {
      return
    }
    if (!(pending instanceof Promise)) {
      close()
      return
    }
    setSaving(true)
    pending.then(
      () => {
        setSaving(false)
        close()
      },
      () => setSaving(false),
    )
  }

  return { save, saving }
}

/** The editor's fields, locked while its save is in flight so nothing typed then is lost. */
export function NoteEditFields({
  saving,
  className,
  children,
}: {
  saving: boolean
  className?: string
  children: ReactNode
}) {
  return (
    <fieldset disabled={saving} className={cn("m-0 min-w-0 border-0 p-0", className)}>
      {children}
    </fieldset>
  )
}

interface NoteEditActionsProps {
  saving: boolean
  /** Omitted for a note with nothing to go back to. */
  onCancel?: () => void
  onSave: () => void
}

export function NoteEditActions({ saving, onCancel, onSave }: NoteEditActionsProps) {
  return (
    <div className="flex justify-end gap-2 pt-4 border-t border-neutral-200">
      {onCancel && (
        <Button variant="outline" onClick={onCancel} disabled={saving}>
          <X className="w-4 h-4 mr-2" />
          Cancel
        </Button>
      )}
      <Button onClick={onSave} disabled={saving}>
        <Save className="w-4 h-4 mr-2" />
        {saving ? "Saving…" : "Save Changes"}
      </Button>
    </div>
  )
}
