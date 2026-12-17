// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { NoteContent } from "@/types/sessions"

export type NoteSaveHandler = (editedNote: NoteContent) => void | Promise<void>

/**
 * Save a note editor's content, then close the editor: at once for a handler
 * that returns nothing, once its promise resolves otherwise. A refused save
 * keeps the editor open with the text; the failed mutation's toast says why.
 */
export function saveNoteEdit(
  onSave: NoteSaveHandler | undefined,
  edited: NoteContent,
  close: () => void,
): void {
  let saving: void | Promise<void>
  try {
    saving = onSave?.(edited)
  } catch {
    return
  }
  if (saving instanceof Promise) {
    saving.then(close, () => {})
  } else {
    close()
  }
}
