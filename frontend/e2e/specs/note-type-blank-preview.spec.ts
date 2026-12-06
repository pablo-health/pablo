// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Preview in the note-type builder: the blank note as the note editor draws
 * it, from the unsaved draft, for a new type and for an adjusted built-in.
 * Typing in it sends nothing, and closing it returns to the builder as it was.
 */

import type { Page, Request } from "@playwright/test"

import { expect, test } from "../fixtures/auth"

const BASE_LABEL = "Psychiatric follow-up (E/M + psychotherapy)"

/** Every write the page makes to the note-type routes while `run` goes. */
async function writesDuring(page: Page, run: () => Promise<void>): Promise<string[]> {
  const writes: string[] = []
  const record = (r: Request) => {
    if (r.method() !== "GET" && new URL(r.url()).pathname.startsWith("/api/note-types")) {
      writes.push(`${r.method()} ${new URL(r.url()).pathname}`)
    }
  }
  page.on("request", record)
  try {
    await run()
  } finally {
    page.off("request", record)
  }
  return writes
}

test("a new note type previews as a blank note to type into, and nothing is saved", async ({
  signedInPage: page,
  api,
}) => {
  const name = `Preview check-in ${Date.now()}`
  await page.goto("/dashboard/settings/note-types")
  await page.getByRole("button", { name: "New note type" }).click()
  await page.getByLabel("Note type name").fill(name)
  const section = page.getByRole("group", { name: "Section 1" })
  await section.getByLabel("Section name").fill("Check-in")
  await section.getByRole("group", { name: "Field 1" }).getByLabel("Field name").fill("What they brought")

  const writes = await writesDuring(page, async () => {
    await page.getByRole("button", { name: "Preview", exact: true }).click()
    const panel = page.getByRole("dialog")
    await expect(panel.getByRole("heading", { name: "Check-in", exact: true })).toBeVisible()
    const box = panel.getByRole("textbox", { name: "What they brought" })
    await box.fill("Felt stuck at work")
    await expect(box).toHaveValue("Felt stuck at work")
    await panel.getByRole("button", { name: "Close" }).click()
    await expect(panel).toHaveCount(0)
  })
  expect(writes).toEqual([])

  // Back where the clinician was, draft intact; the type was never saved.
  await expect(page.getByLabel("Note type name")).toHaveValue(name)
  const { note_types } = await api.get<{ note_types: Array<{ label: string }> }>("/api/note-types")
  expect(note_types.map((t) => t.label)).not.toContain(name)
})

test("an adjusted built-in previews with its changes: the hidden field gone, the added one there", async ({
  signedInPage: page,
}) => {
  await page.goto("/dashboard/settings/note-types")
  await page.getByRole("button", { name: `Start from ${BASE_LABEL}` }).click()
  await page.getByRole("button", { name: "Hide Side effects" }).click()
  await page.getByRole("button", { name: "Add a field to Plan" }).click()
  await page.getByRole("group", { name: "Your field 1 in Plan" }).getByLabel("Field name").fill("Shared decision")

  await page.getByRole("button", { name: "Preview", exact: true }).click()
  const panel = page.getByRole("dialog")
  await expect(panel.getByRole("textbox", { name: "Chief complaint" })).toBeVisible()
  await expect(panel.getByRole("textbox", { name: "Shared decision" })).toBeVisible()
  await expect(panel.getByRole("textbox", { name: "Side effects" })).toHaveCount(0)
})
