// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"
import type { PracticeNoteTypeSpec } from "@/types/noteTypes"
import { NotePreview } from "../NotePreview"

const SPEC: PracticeNoteTypeSpec = {
  label: "Coaching check-in",
  description: "",
  system_prompt: "",
  user_template: "",
  sections: [
    {
      key: "check_in",
      label: "Check-in",
      fields: [
        { key: "report", label: "What they brought", kind: "text", ai_hint: "" },
        { key: "wins", label: "Wins this week", kind: "list", ai_hint: "" },
      ],
    },
    { key: "dx", label: "Diagnoses", fields: [{ key: "stated", label: "Stated diagnoses", kind: "diagnoses", ai_hint: "" }] },
  ],
  inputs: [],
}

let fetchSpy: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  fetchSpy = vi.spyOn(globalThis, "fetch")
})

afterEach(() => {
  fetchSpy.mockRestore()
})

const openPreview = () => {
  fireEvent.click(screen.getByRole("button", { name: "Preview" }))
  return screen.getByRole("dialog")
}

describe("NotePreview", () => {
  it("draws the blank note from the draft, every field ready to type into", () => {
    render(<NotePreview shape={SPEC} errors={{}} />)
    const dialog = openPreview()

    expect(within(dialog).getByRole("heading", { name: "Check-in" })).toBeInTheDocument()
    expect(within(dialog).getByRole("heading", { name: "Diagnoses" })).toBeInTheDocument()
    expect(within(dialog).getByRole("textbox", { name: "What they brought" })).toHaveValue("")
    expect(within(dialog).getByRole("textbox", { name: "Wins this week" })).toHaveAttribute(
      "placeholder",
      "One item per line",
    )
    expect(within(dialog).getByRole("group", { name: "Stated diagnoses" })).toBeInTheDocument()
    // A rehearsal: nothing offers to save, and no AI badge on a blank note.
    expect(within(dialog).queryByRole("button", { name: /save/i })).not.toBeInTheDocument()
    expect(within(dialog).queryByText("AI Generated")).not.toBeInTheDocument()
  })

  it("keeps typing in the panel, sends nothing, and forgets it on close", () => {
    render(<NotePreview shape={SPEC} errors={{}} />)
    let dialog = openPreview()

    fireEvent.change(within(dialog).getByRole("textbox", { name: "What they brought" }), {
      target: { value: "Felt stuck at work" },
    })
    fireEvent.click(within(dialog).getByRole("button", { name: "Add a diagnosis" }))
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Diagnosis 1" }), {
      target: { value: "Adjustment disorder" },
    })
    expect(within(dialog).getByRole("textbox", { name: "What they brought" })).toHaveValue("Felt stuck at work")

    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }))
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()

    dialog = openPreview()
    expect(within(dialog).getByRole("textbox", { name: "What they brought" })).toHaveValue("")
    expect(within(dialog).queryByRole("textbox", { name: "Diagnosis 1" })).not.toBeInTheDocument()
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it("shows the editor's messages instead of the note while the draft has errors", () => {
    render(
      <NotePreview
        shape={SPEC}
        errors={{ "sections.0.label": ["Give the section a name"], "": ["Two fields share a name"] }}
      />,
    )
    const dialog = openPreview()

    const alert = within(dialog).getByRole("alert")
    expect(alert).toHaveTextContent("Give the section a name")
    expect(alert).toHaveTextContent("Two fields share a name")
    expect(within(dialog).queryByRole("textbox", { name: "What they brought" })).not.toBeInTheDocument()
  })
})
