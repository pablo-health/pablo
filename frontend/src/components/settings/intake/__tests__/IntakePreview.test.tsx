// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The builder's Preview: the draft walked with the portal's screens.
 *
 * What matters: it opens on a phone frame and switches to desktop; a rule
 * takes effect as the reviewer answers; nothing is written anywhere, the
 * send button is inert; and closing it drops the answers.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import * as patientApi from "@/lib/api/patientIntake"
import * as documentsApi from "@/lib/api/intakeDocuments"
import type { IntakeDocument } from "@/types/intakeDocuments"
import type { IntakeItemInput } from "@/types/intakePackets"
import { IntakePreviewButton, previewItems } from "../IntakePreview"
import { PREVIEW_SEND_OFF, PREVIEW_SIGNING_OFF, PREVIEW_UPLOAD_OFF } from "../intakeCopy"

vi.mock("@/lib/api/patientIntake", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/patientIntake")>()
  return {
    ...actual,
    fetchAssignment: vi.fn(),
    saveAnswer: vi.fn(),
    submitAssignment: vi.fn(),
    fetchConsentDocument: vi.fn(),
    listSignatures: vi.fn(),
    signConsentDocument: vi.fn(),
    saveIntakeCoverage: vi.fn(),
  }
})

vi.mock("@/lib/api/intakeDocuments", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/intakeDocuments")>()
  return { ...actual, getIntakeDocument: vi.fn(), listPublishedVersions: vi.fn() }
})

const FOLLOW_UP = "What, and roughly how often?"

function draftItem(key: string, item_type: IntakeItemInput["item_type"], label: string | null, config = {}): IntakeItemInput {
  return {
    key,
    item_type,
    required: false,
    resign_on_new_version: false,
    label,
    help_text: null,
    config,
  }
}

/** A yes-or-no, and a follow-up that only a yes opens. */
const BRANCHING: IntakeItemInput[] = [
  draftItem("substances", "yes_no", "Do you drink alcohol or use any other substances?"),
  draftItem("which", "free_text", FOLLOW_UP, {
    max_len: 500,
    visible_when: { item_key: "substances", op: "eq", value: true },
  }),
]

const fetchSpy = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  // Any request at all, not only the mocked clients: a preview reads at
  // most a consent document, and nothing on this form is one.
  vi.stubGlobal("fetch", fetchSpy)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function renderPreview(items: IntakeItemInput[] = BRANCHING) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <IntakePreviewButton items={items} />
    </QueryClientProvider>,
  )
}

async function openPreview(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByTestId("intake-preview-open"))
  return screen.findByTestId("intake-preview")
}

describe("the form preview", () => {
  it("opens on a phone frame and switches to desktop", async () => {
    const user = userEvent.setup()
    renderPreview()
    await openPreview(user)

    const frame = screen.getByTestId("intake-preview-frame")
    expect(frame).toHaveAttribute("data-frame", "phone")
    expect(screen.getByTestId("intake-preview-phone")).toHaveAttribute("aria-pressed", "true")

    await user.click(screen.getByTestId("intake-preview-desktop"))
    expect(screen.getByTestId("intake-preview-frame")).toHaveAttribute("data-frame", "desktop")
    expect(screen.getByTestId("intake-preview-desktop")).toHaveAttribute("aria-pressed", "true")
  })

  it("shows a follow-up the moment the answer that opens it is given, and hides it again", async () => {
    const user = userEvent.setup()
    renderPreview()
    await openPreview(user)

    // No answer yet: the follow-up is not on the walk.
    await user.click(screen.getByTestId("forms-continue"))
    expect(await screen.findByTestId("forms-review")).not.toHaveTextContent(FOLLOW_UP)

    await user.click(screen.getByTestId("forms-review-back"))
    await user.click(within(screen.getByTestId("forms-yes-no")).getByText("Yes"))
    await user.click(screen.getByTestId("forms-continue"))
    expect(await screen.findByRole("heading", { name: FOLLOW_UP })).toBeVisible()

    await user.click(screen.getByTestId("forms-back"))
    await user.click(within(screen.getByTestId("forms-yes-no")).getByText("No"))
    await user.click(screen.getByTestId("forms-continue"))
    expect(await screen.findByTestId("forms-review")).not.toHaveTextContent(FOLLOW_UP)
  })

  it("writes nothing, and its send button is inert", async () => {
    const user = userEvent.setup()
    renderPreview()
    await openPreview(user)

    await user.click(within(screen.getByTestId("forms-yes-no")).getByText("Yes"))
    await user.click(screen.getByTestId("forms-continue"))
    await user.type(await screen.findByTestId("forms-free-text"), "Weekends")
    await user.click(screen.getByTestId("forms-continue"))

    const send = await screen.findByTestId("forms-submit")
    expect(send).toBeDisabled()
    expect(send).toHaveTextContent(PREVIEW_SEND_OFF)
    await user.click(send)

    expect(patientApi.saveAnswer).not.toHaveBeenCalled()
    expect(patientApi.submitAssignment).not.toHaveBeenCalled()
    expect(patientApi.fetchAssignment).not.toHaveBeenCalled()
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it("drops the answers when it is closed", async () => {
    const user = userEvent.setup()
    renderPreview()
    await openPreview(user)

    await user.click(within(screen.getByTestId("forms-yes-no")).getByText("Yes"))
    await user.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByTestId("intake-preview")).not.toBeInTheDocument())

    await openPreview(user)
    expect(within(screen.getByTestId("forms-yes-no")).getByLabelText("Yes")).not.toBeChecked()
  })

  it("draws a consent document read-only from the published wording, and an upload with a note", async () => {
    vi.mocked(documentsApi.listPublishedVersions).mockResolvedValue([
      {
        id: "doc-v2",
        document_key: "consent",
        title: "Consent to treatment",
        body_markdown: "",
        rendered_html: "<p>The words of the consent.</p>",
        version: 2,
        digest: "",
        published_at: "2026-11-01T00:00:00Z",
        requires_signature: true,
        signer_roles: [],
        created_at: "2026-11-01T00:00:00Z",
      } satisfies IntakeDocument,
    ])
    const user = userEvent.setup()
    renderPreview([
      draftItem("consent", "consent_document", null, { document_key: "consent" }),
      draftItem("card", "insurance_card", "Your insurance card"),
    ])
    await openPreview(user)

    expect(await screen.findByTestId("forms-consent-document")).toHaveTextContent(
      "The words of the consent.",
    )
    expect(documentsApi.listPublishedVersions).toHaveBeenCalledWith("consent")
    expect(screen.getByTestId("forms-item-offline")).toHaveTextContent(PREVIEW_SIGNING_OFF)
    expect(patientApi.fetchConsentDocument).not.toHaveBeenCalled()
    expect(patientApi.listSignatures).not.toHaveBeenCalled()

    await user.click(screen.getByTestId("forms-continue"))
    expect(await screen.findByTestId("forms-item-offline")).toHaveTextContent(PREVIEW_UPLOAD_OFF)

    await user.click(screen.getByTestId("forms-continue"))
    expect(await screen.findByTestId("forms-review")).toBeInTheDocument()
    expect(patientApi.fetchConsentDocument).not.toHaveBeenCalled()
  })
})

describe("previewItems", () => {
  it("points a consent question at the version it was given, or the newest published", () => {
    const [chosen, newest, pinned] = previewItems([
      draftItem("a", "consent_document", null, { document_key: "k", chosen_version_id: "v-chosen" }),
      draftItem("b", "consent_document", null, { document_key: "k" }),
      draftItem("c", "consent_document", null, { document_key: "k", document_version_id: "v-pinned" }),
    ])
    expect(chosen.config.document_version_id).toBe("v-chosen")
    expect(newest.config.document_version_id).toBe("newest:k")
    expect(pinned.config.document_version_id).toBe("v-pinned")
    expect(chosen).toMatchObject({ id: "a", key: "a", position: 0, value: null })
  })
})
