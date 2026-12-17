// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"
import { ApiError } from "@/lib/api/client"
import type { NoteTypeBase, PracticeNoteTypeSpec } from "@/types/noteTypes"
import { BasedNoteTypeEditor } from "../BasedNoteTypeEditor"
import { NoteTypeEditor } from "../NoteTypeEditor"
import { basedDraftFrom } from "../basedModel"
import { draftFromSpec } from "../editorModel"

const saveMutate = vi.fn()

vi.mock("@/hooks/useNoteTypes", () => ({
  useSavePracticeNoteType: () => ({ mutate: saveMutate, isPending: false }),
  useResolveNoteTypeSpec: () => ({ mutate: vi.fn(), isPending: false }),
  usePreviewNoteDraft: () => ({ mutate: vi.fn(), isPending: false }),
}))
vi.mock("@/hooks/useSessions", () => ({
  useSessionList: () => ({ data: undefined }),
  useSession: () => ({ data: undefined }),
}))

const SPEC: PracticeNoteTypeSpec = {
  label: "",
  description: "",
  system_prompt: "",
  user_template: null,
  sections: [{ key: "check_in", label: "Check-in", fields: [{ key: "report", label: "Report", kind: "text", ai_hint: "" }] }],
  inputs: [],
}

const BASE: NoteTypeBase = {
  key: "follow_up",
  label: "Follow-up",
  description: "",
  slug: "follow_up",
  spec: { ...SPEC, label: "Follow-up", sections: [{ ...SPEC.sections[0], key: "subjective", label: "Subjective" }] },
  required_fields: [],
  samples: [],
}

/** The next save fails the way the API rejects a spec: a validation issue at `loc`. */
function failNextSave(loc: string[], msg: string) {
  saveMutate.mockImplementationOnce((_vars, { onError }) =>
    onError(new ApiError("VALIDATION_ERROR", "Invalid", { validation: [{ loc, msg }] }, 422)),
  )
}

function previewText() {
  fireEvent.click(screen.getByRole("button", { name: "Preview" }))
  const dialog = screen.getByRole("dialog")
  const text = dialog.textContent ?? ""
  fireEvent.click(within(dialog).getByRole("button", { name: "Close" }))
  return text
}

beforeEach(() => {
  saveMutate.mockReset()
})

describe("note-type editors after a failed save", () => {
  it("NoteTypeEditor: fixing the name clears the error, and Preview shows the note", () => {
    failNextSave(["body", "label"], "Value error, Give the note type a name.")
    render(
      <NoteTypeEditor initial={draftFromSpec(SPEC, null)} samples={[]} takenKeys={[]} onSaved={vi.fn()} onCancel={vi.fn()} />,
    )

    fireEvent.click(screen.getByRole("button", { name: "Save note type" }))
    expect(screen.getByText("Give the note type a name.")).toBeInTheDocument()
    expect(screen.getByLabelText("Note type name")).toHaveAttribute("aria-invalid", "true")
    expect(previewText()).toContain("Fix these in the note type first")

    fireEvent.change(screen.getByLabelText("Note type name"), { target: { value: "Coaching check-in" } })
    expect(screen.queryByText("Give the note type a name.")).not.toBeInTheDocument()
    expect(screen.getByLabelText("Note type name")).not.toHaveAttribute("aria-invalid")
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    const text = previewText()
    expect(text).not.toContain("Fix these in the note type first")
    expect(text).toContain("Check-in")
  })

  it("BasedNoteTypeEditor: fixing the instructions clears the error, and Preview shows the note", () => {
    failNextSave(["body", "patch", "system_prompt_append"], "Keep instructions under 2000 characters.")
    render(
      <BasedNoteTypeEditor
        initial={{ ...basedDraftFrom(BASE), label: "My follow-up", instructions: "x".repeat(2001) }}
        takenKeys={[]}
        onSaved={vi.fn()}
        onCancel={vi.fn()}
        onDetach={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole("button", { name: "Save note type" }))
    expect(screen.getAllByText("Keep instructions under 2000 characters.")).not.toHaveLength(0)
    expect(screen.getByLabelText(/Instructions to add/)).toHaveAttribute("aria-invalid", "true")
    expect(previewText()).toContain("Fix these in the note type first")

    fireEvent.change(screen.getByLabelText(/Instructions to add/), { target: { value: "Be brief." } })
    expect(screen.queryByText("Keep instructions under 2000 characters.")).not.toBeInTheDocument()
    expect(screen.getByLabelText(/Instructions to add/)).not.toHaveAttribute("aria-invalid")
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    const text = previewText()
    expect(text).not.toContain("Fix these in the note type first")
    expect(text).toContain("Subjective")
  })
})
