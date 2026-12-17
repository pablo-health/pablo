// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Saving a note edit on the standalone note page, against the real page, the
 * real note hooks and apiClient, with only `fetch` stubbed.
 *
 * A save the server refuses must keep the editor open with the clinician's
 * text, and must not leave a rejected promise for the global error reporter.
 * The refusal here is the HTML 403 a proxy in front of the API answers with,
 * so it carries no error envelope.
 */

import { Suspense } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, fireEvent, screen, waitFor } from "@testing-library/react"
import { setApiUrl } from "@/lib/api/client"
import { renderWithProviders } from "@/test/renderWithProviders"
import { createMockNote } from "@/test/factories"
import type { Note } from "@/types/notes"
import StandaloneNotePage from "../page"

vi.mock("@/lib/auth/provider", () => ({
  getClientAuthProvider: () => ({ getIdToken: () => Promise.resolve("tok") }),
}))
vi.mock("@/lib/api/client.extensions", () => ({ apiErrorInterceptors: [] }))
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }))

// Panels around the note read their own endpoints; not under test here.
vi.mock("@/hooks/usePatients", () => ({ usePatient: () => ({ data: undefined }) }))
vi.mock("@/hooks/useNoteSigning", () => ({
  useNoteSigning: () => ({ data: undefined }),
  useSignNote: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock("@/hooks/useVisitTimes", () => ({ useVisitPdfLines: () => [] }))
vi.mock("@/hooks/usePreferences", () => ({ useUserTimeZone: () => "UTC" }))
vi.mock("@/hooks/useNoteTypes", () => ({ useNoteTypeLabel: () => (key: string) => key }))
vi.mock("@/components/notes/signing/NoteSignaturePanel", () => ({
  NoteSignaturePanel: () => null,
}))
vi.mock("@/components/notes/signing/SigningDialogs", () => ({ SignNoteDialog: () => null }))

// A note written by hand opens straight in the editor.
const NOTE = createMockNote({
  id: "n1",
  patient_id: "p1",
  session_id: null,
  note_type: "narrative",
  content: null,
  content_edited: null,
})

const json = (body: unknown) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  })

/** The note endpoint, answering PATCH with `patchResponse` and GET with the note as stored. */
function stubFetch(patchResponse: (saved: Note) => Response) {
  let stored = NOTE
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.endsWith("/api/notes/n1") && init?.method === "PATCH") {
      const { content_edited } = JSON.parse(String(init.body)) as Pick<Note, "content_edited">
      const response = patchResponse({ ...stored, content_edited })
      if (response.ok) stored = { ...stored, content_edited }
      return Promise.resolve(response)
    }
    if (url.endsWith("/api/notes/n1")) return Promise.resolve(json(stored))
    return Promise.resolve(json({}))
  })
  vi.stubGlobal("fetch", fetchMock)
  return fetchMock
}

const refusedByProxy = () =>
  new Response("<html><body>403 Forbidden</body></html>", {
    status: 403,
    headers: { "content-type": "text/html" },
  })

const unhandled: unknown[] = []
const onUnhandled = (reason: unknown) => unhandled.push(reason)

beforeEach(() => {
  setApiUrl("http://test")
  unhandled.length = 0
  process.on("unhandledRejection", onUnhandled)
})

afterEach(() => {
  process.off("unhandledRejection", onUnhandled)
  vi.unstubAllGlobals()
})

async function typeAndSave(text: string) {
  await act(async () => {
    renderWithProviders(
      <Suspense fallback={null}>
        <StandaloneNotePage params={Promise.resolve({ id: "p1", noteId: "n1" })} />
      </Suspense>,
    )
  })
  const body = await screen.findByLabelText("Narrative note body")
  fireEvent.change(body, { target: { value: text } })
  await act(async () => {
    fireEvent.click(screen.getByText("Save Changes"))
  })
}

/** Let the refused save's rollback, refetch and rejection all run out. */
async function settle(fetchMock: ReturnType<typeof stubFetch>) {
  await waitFor(() => {
    const reads = fetchMock.mock.calls.filter(
      ([url, init]) => String(url).endsWith("/api/notes/n1") && init?.method === "GET",
    )
    expect(reads.length).toBeGreaterThanOrEqual(2)
  })
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)))
}

describe("StandaloneNotePage saving an edit", () => {
  it("keeps the editor open with the text when the save is refused", async () => {
    const fetchMock = stubFetch(refusedByProxy)

    await typeAndSave("Client reports better sleep.")
    await settle(fetchMock)

    expect(screen.getByLabelText("Narrative note body")).toHaveValue(
      "Client reports better sleep.",
    )
    expect(screen.getByText("Save Changes")).toBeInTheDocument()
  })

  it("leaves no unhandled rejection when the save is refused", async () => {
    const fetchMock = stubFetch(refusedByProxy)

    await typeAndSave("Client reports better sleep.")
    await settle(fetchMock)

    expect(unhandled).toEqual([])
  })

  it("closes the editor once the save lands", async () => {
    stubFetch(json)

    await typeAndSave("Saved text.")

    await waitFor(() => expect(screen.queryByText("Save Changes")).not.toBeInTheDocument())
    expect(unhandled).toEqual([])
  })
})
