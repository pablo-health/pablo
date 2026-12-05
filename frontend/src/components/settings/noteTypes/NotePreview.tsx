// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { Eye } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { SchemaNoteBody } from "@/components/sessions/SchemaNoteView"
import type { PracticeNoteTypeSpec } from "@/types/noteTypes"
import { FieldMessages } from "./EditorParts"
import { definitionFromDraft, type FieldErrors } from "./editorModel"

interface NotePreviewProps {
  /** The note's sections and fields as the editor stands, saved or not. */
  shape: PracticeNoteTypeSpec
  /** The messages the editor is showing; while there are any, they show here instead of the note. */
  errors: FieldErrors
}

/**
 * The blank note a clinician fills in with this type, drawn by the note
 * editor itself. Typing stays in the panel and is gone when it closes.
 */
export function NotePreview({ shape, errors }: NotePreviewProps) {
  const [open, setOpen] = useState(false)
  const messages = Object.values(errors).flat()

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
        <Eye className="mr-2 h-4 w-4" />
        Preview
      </Button>
      <DialogContent className="sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>Preview: {shape.label || "New note type"}</DialogTitle>
          <DialogDescription>The blank note as you will fill it in. Try typing; nothing here is saved.</DialogDescription>
        </DialogHeader>
        {messages.length > 0 ? (
          <div role="alert">
            <p className="text-[13px] font-semibold text-foreground">Fix these in the note type first:</p>
            <FieldMessages messages={messages} />
          </div>
        ) : (
          <SchemaNoteBody definition={definitionFromDraft(shape)} note={null} noteEdited={null} preview />
        )}
      </DialogContent>
    </Dialog>
  )
}
