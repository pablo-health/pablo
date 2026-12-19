// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The Documents card in Settings > Patient portal.
 *
 * What matters here is the difference between a draft and a published
 * version, because everything else on the screen follows from it. A draft
 * gets an editor and a Publish button; a published version gets the words
 * it froze, a line saying what to do instead, and a way to start the next
 * one. The server refuses the edit either way — this is so a practice does
 * not type into a box whose contents can never be saved.
 *
 * The preview is asserted to be the server's `rendered_html` rather than
 * anything rendered here, which is the property that keeps what a practice
 * proofreads the same as what a patient is shown.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { IntakeDocumentsCard } from "../IntakeDocumentsCard"
import {
  ADD_EMAIL_CONSENT_DOCUMENT,
  DOCUMENTS_EMPTY,
  DOCUMENT_NAME_LABEL,
  DOCUMENT_PUBLISHED_NOTICE,
  DRAFT_BADGE,
  NEW_DOCUMENT_NAME,
  NOT_IN_A_PACKET,
  PUBLISHED_BADGE,
  USED_IN,
} from "../intakeCopy"
import { PRACTICE_ADMIN_ONLY } from "../../practiceAdminAccess"
import type { IntakeDocument } from "@/types/intakeDocuments"

const mockUseDocuments = vi.fn()
const mockCreate = vi.fn()
const mockSave = vi.fn()
const mockPublish = vi.fn()
const mockNewVersion = vi.fn()
const mockAdopt = vi.fn()

const mockUseUsage = vi.fn()

/** What the publish mutation last failed with, so a test can set it. */
let publishError: Error | null = null

vi.mock("@/hooks/useIntakePackets", () => ({
  useDocumentUsage: () => mockUseUsage(),
}))

vi.mock("@/hooks/useIntakeDocuments", () => ({
  useIntakeDocuments: () => mockUseDocuments(),
  useCreateIntakeDocument: () => ({ mutate: mockCreate, isPending: false, error: null }),
  useSaveIntakeDocument: () => ({ mutate: mockSave, isPending: false, error: null }),
  usePublishIntakeDocument: () => ({ mutate: mockPublish, isPending: false, error: publishError }),
  useNewIntakeDocumentVersion: () => ({ mutate: mockNewVersion, isPending: false, error: null }),
  useAdoptIntakeStarter: () => ({ mutate: mockAdopt, isPending: false, error: null }),
}))

let isPracticeAdmin = true

vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({ data: { is_practice_admin: isPracticeAdmin } }),
}))

const DRAFT: IntakeDocument = {
  id: "document-2",
  document_key: "key-1",
  title: "Consent for treatment",
  body_markdown: "# Consent\n\nPlease read this.",
  rendered_html: "<h2>Consent</h2>\n<p>Please read this.</p>",
  version: 2,
  digest: "a".repeat(64),
  published_at: null,
  requires_signature: true,
  signer_roles: ["patient"],
  created_at: "2026-09-02T10:00:00Z",
}

const PUBLISHED: IntakeDocument = {
  ...DRAFT,
  id: "document-1",
  version: 1,
  rendered_html: "<h2>Consent</h2>\n<p>The words that went live.</p>",
  published_at: "2026-09-01T12:00:00Z",
}

/** The list starts closed; every test below is about what is in it. */
function renderOpen() {
  const view = render(<IntakeDocumentsCard />)
  fireEvent.click(screen.getByRole("button", { name: /^Show / }))
  return view
}

describe("IntakeDocumentsCard", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    publishError = null
    isPracticeAdmin = true
    mockUseDocuments.mockReturnValue({ data: [DRAFT] })
    mockUseUsage.mockReturnValue({ data: [] })
  })

  describe("where each document is used", () => {
    it("names each packet that asks for it, linking to that packet", () => {
      mockUseUsage.mockReturnValue({
        data: [
          {
            document_key: "key-1",
            packets: [
              { id: "packet-a", name: "New client intake" },
              { id: "packet-b", name: "Couples intake" },
            ],
          },
        ],
      })
      renderOpen()

      expect(screen.getByText(USED_IN, { exact: false })).toBeInTheDocument()
      expect(screen.getByRole("link", { name: "New client intake" })).toHaveAttribute(
        "href",
        "/dashboard/settings/portal?packet=packet-a",
      )
      expect(screen.getByRole("link", { name: "Couples intake" })).toHaveAttribute(
        "href",
        "/dashboard/settings/portal?packet=packet-b",
      )
    })

    it("says so when no packet asks for it", () => {
      renderOpen()
      expect(screen.getByText(NOT_IN_A_PACKET)).toBeInTheDocument()
    })

    it("says nothing while the answer is loading", () => {
      // "Not in a packet yet" before the answer arrives would be untrue for
      // every document that is in one.
      mockUseUsage.mockReturnValue({ data: undefined })
      renderOpen()
      expect(screen.queryByText(NOT_IN_A_PACKET)).not.toBeInTheDocument()
    })
  })

  it("starts closed, saying how many documents there are", () => {
    render(<IntakeDocumentsCard />)

    const toggle = screen.getByRole("button", { name: "Show 1 document" })
    expect(toggle).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("Consent for treatment")).not.toBeInTheDocument()

    fireEvent.click(toggle)
    expect(screen.getByText("Consent for treatment")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Hide documents" })).toHaveAttribute("aria-expanded", "true")
  })

  it("gives no count while the list is still loading", () => {
    // "Show 0 documents" flashed on dev before the list arrived.
    mockUseDocuments.mockReturnValue({ data: undefined })

    render(<IntakeDocumentsCard />)

    expect(screen.getByRole("button", { name: "Show documents" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^Show 0 / })).not.toBeInTheDocument()
  })

  describe("the email consent wording", () => {
    it("offers the practice a copy to edit, and opens it", () => {
      renderOpen()

      fireEvent.click(screen.getByRole("button", { name: ADD_EMAIL_CONSENT_DOCUMENT }))

      expect(mockAdopt).toHaveBeenCalledWith("email_consent", expect.anything())
    })

    it("opens the practice's copy at its newest version, whatever it is called now", () => {
      mockUseDocuments.mockReturnValue({ data: [{ ...DRAFT, title: "Consent to email" }] })
      mockAdopt.mockImplementation((_key, { onSuccess }) =>
        onSuccess({ document: PUBLISHED, items: [] }),
      )
      renderOpen()

      fireEvent.click(screen.getByRole("button", { name: ADD_EMAIL_CONSENT_DOCUMENT }))

      expect(screen.getByLabelText(DOCUMENT_NAME_LABEL)).toHaveValue("Consent to email")
    })

    it("is not offered to someone who cannot edit documents", () => {
      isPracticeAdmin = false
      renderOpen()

      expect(
        screen.queryByRole("button", { name: ADD_EMAIL_CONSENT_DOCUMENT }),
      ).not.toBeInTheDocument()
    })
  })

  it("says so when the practice has no documents", () => {
    mockUseDocuments.mockReturnValue({ data: [] })

    renderOpen()

    expect(screen.getByText(DOCUMENTS_EMPTY)).toBeInTheDocument()
  })

  it("lists each document with its version and state", () => {
    renderOpen()

    expect(screen.getByText("Consent for treatment")).toBeInTheDocument()
    expect(screen.getByText("Version 2")).toBeInTheDocument()
    expect(screen.getByText(DRAFT_BADGE)).toBeInTheDocument()
  })

  it("shows the published state when the newest version is frozen", () => {
    mockUseDocuments.mockReturnValue({ data: [PUBLISHED] })

    renderOpen()

    expect(screen.getByText(PUBLISHED_BADGE)).toBeInTheDocument()
  })

  it("a draft opens into an editor holding its own text", async () => {
    const user = userEvent.setup()
    renderOpen()

    await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))

    expect(screen.getByLabelText("Name")).toHaveValue("Consent for treatment")
    expect(screen.getByLabelText("What they read")).toHaveValue(DRAFT.body_markdown)
  })

  it("the preview is the rendering the server sent", async () => {
    const user = userEvent.setup()
    renderOpen()

    await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))

    expect(screen.getByLabelText("Preview")).toContainHTML(DRAFT.rendered_html)
  })

  it("saving sends the title and the text together", async () => {
    const user = userEvent.setup()
    renderOpen()

    await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))
    await user.type(screen.getByLabelText("Name"), "!")
    await user.click(screen.getByRole("button", { name: "Save" }))

    expect(mockSave).toHaveBeenCalledWith({
      id: "document-2",
      input: {
        title: "Consent for treatment!",
        body_markdown: DRAFT.body_markdown,
      },
    })
  })

  it("publishing names the open document", async () => {
    const user = userEvent.setup()
    renderOpen()

    await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))
    await user.click(screen.getByRole("button", { name: "Publish" }))

    expect(mockPublish).toHaveBeenCalledWith("document-2")
  })

  it("a published version offers a new one instead of an editor", async () => {
    const user = userEvent.setup()
    mockUseDocuments.mockReturnValue({ data: [PUBLISHED] })
    renderOpen()

    await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))

    expect(screen.getByText(DOCUMENT_PUBLISHED_NOTICE)).toBeInTheDocument()
    expect(screen.queryByLabelText("What they read")).not.toBeInTheDocument()

    await user.click(screen.getByRole("button", { name: "Start a new version" }))
    expect(mockNewVersion).toHaveBeenCalledWith("document-1", expect.anything())
  })

  it("a published version still shows the words it froze", async () => {
    const user = userEvent.setup()
    mockUseDocuments.mockReturnValue({ data: [PUBLISHED] })
    renderOpen()

    await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))

    expect(screen.getByText("The words that went live.")).toBeInTheDocument()
  })

  it("adding a document asks for one", async () => {
    const user = userEvent.setup()
    renderOpen()

    await user.click(screen.getByRole("button", { name: "Add a document" }))

    expect(mockCreate).toHaveBeenCalledWith(
      { title: NEW_DOCUMENT_NAME, body_markdown: "" },
      expect.anything()
    )
  })

  it("what the server said about a refused publish is shown as it said it", async () => {
    const user = userEvent.setup()
    publishError = new Error("This version is already published.")
    renderOpen()

    await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))

    expect(screen.getByRole("alert")).toHaveTextContent("This version is already published.")
  })

  describe("for a clinician who is not the owner or a practice admin", () => {
    beforeEach(() => {
      isPracticeAdmin = false
    })

    it("shows a draft's words with nothing to change them", async () => {
      const user = userEvent.setup()
      renderOpen()

      expect(screen.getByText(PRACTICE_ADMIN_ONLY)).toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Add a document" })).not.toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))

      expect(screen.getByText("Please read this.")).toBeInTheDocument()
      expect(screen.queryByLabelText("Name")).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Publish" })).not.toBeInTheDocument()
    })

    it("offers no new version of a published one, and no line telling them to start one", async () => {
      const user = userEvent.setup()
      mockUseDocuments.mockReturnValue({ data: [PUBLISHED] })
      renderOpen()

      await user.click(screen.getByRole("button", { name: /Consent for treatment/ }))

      expect(screen.getByText("The words that went live.")).toBeInTheDocument()
      expect(screen.queryByText(DOCUMENT_PUBLISHED_NOTICE)).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: /new version/i })).not.toBeInTheDocument()
    })
  })
})
