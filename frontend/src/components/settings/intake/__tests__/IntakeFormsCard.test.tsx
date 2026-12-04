// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The Forms card in Settings > Patient portal.
 *
 * What matters here is the wiring the editor cannot see: which form is open,
 * which of its versions, and that publishing and saving name that version.
 * The questions themselves are the editor's tests.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { IntakeFormsCard } from "../IntakeFormsCard"
import { DRAFT_BADGE, EMPTY_STATE, PUBLISHED_BADGE } from "../intakeCopy"
import { PRACTICE_ADMIN_ONLY } from "../../practiceAdminAccess"
import type { IntakeTemplate, IntakeVersionDetail } from "@/types/intakePackets"

const mockUseTemplates = vi.fn()
const mockUseVersion = vi.fn()
const mockCreateTemplate = vi.fn()
const mockUpdateTemplate = vi.fn()
const mockCreateVersion = vi.fn()
const mockSaveItems = vi.fn()
const mockPublish = vi.fn()

// The card asks which documents a consent question could point at. The
// picker itself is the item editor's test; here it only has to not be a
// network call.
const mockUsePublishedDocuments = vi.fn()

const mockSearchParams = vi.hoisted(() => ({ current: new URLSearchParams() }))
vi.mock("next/navigation", () => ({
  useSearchParams: () => mockSearchParams.current,
}))

vi.mock("@/hooks/useIntakeDocuments", () => ({
  usePublishedIntakeDocuments: () => mockUsePublishedDocuments(),
  useIntakeStarters: () => ({ data: [] }),
  useAdoptIntakeStarter: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))

// The measure picker is built from the server's catalogue. Nothing on this
// card reads it, but the card holds the query, so it has to answer.
vi.mock("@/hooks/useInstruments", () => ({
  useInstruments: () => ({ data: [] }),
}))

// And which blank forms a document question could offer. Same arrangement
// and same reason as the documents above.
const mockUseBlankForms = vi.fn()

vi.mock("@/hooks/useIntakeBlankForms", () => ({
  useIntakeBlankForms: () => mockUseBlankForms(),
}))

vi.mock("@/hooks/useIntakePackets", () => ({
  useIntakeTemplates: () => mockUseTemplates(),
  useIntakeVersion: (...args: unknown[]) => mockUseVersion(...args),
  useCreateIntakeTemplate: () => ({ mutate: mockCreateTemplate, isPending: false, error: null }),
  useCreateIntakeVersion: () => ({ mutate: mockCreateVersion, isPending: false, error: null }),
  useSaveIntakeItems: () => ({ mutate: mockSaveItems, isPending: false, error: null }),
  usePublishIntakeVersion: () => ({ mutate: mockPublish, isPending: false, error: null }),
  useUpdateIntakeTemplate: () => ({ mutate: mockUpdateTemplate, isPending: false, error: null }),
}))

let isPracticeAdmin = true

vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({ data: { is_practice_admin: isPracticeAdmin } }),
}))

const DRAFT: IntakeVersionDetail = {
  id: "version-2",
  template_id: "template-1",
  version: 2,
  published_at: null,
  created_at: "2026-09-02T10:00:00Z",
  items: [
    {
      id: "item-1",
      key: "reason",
      position: 0,
      item_type: "reason",
      required: true,
      resign_on_new_version: false,
      label: null,
      help_text: null,
      config: {},
    },
  ],
}

const TEMPLATE: IntakeTemplate = {
  id: "template-1",
  name: "Intake",
  client_title: null,
  created_at: "2026-09-01T10:00:00Z",
  archived_at: null,
  versions: [
    { id: "version-2", version: 2, published_at: null, created_at: "2026-09-02T10:00:00Z" },
    {
      id: "version-1",
      version: 1,
      published_at: "2026-09-01T12:00:00Z",
      created_at: "2026-09-01T10:00:00Z",
    },
  ],
}

describe("IntakeFormsCard", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockSearchParams.current = new URLSearchParams()
    isPracticeAdmin = true
    mockUseTemplates.mockReturnValue({ data: [TEMPLATE] })
    mockUseVersion.mockReturnValue({ data: DRAFT })
    mockUsePublishedDocuments.mockReturnValue({ data: [] })
    mockUseBlankForms.mockReturnValue({ data: [] })
  })

  it("says so when the practice has no forms", () => {
    mockUseTemplates.mockReturnValue({ data: [] })

    render(<IntakeFormsCard />)

    expect(screen.getByText(EMPTY_STATE)).toBeInTheDocument()
  })

  it("does not say there are no packets while the list is still loading", () => {
    // Seen on dev: the card said "No packets yet" for a moment on a practice
    // with dozens, before the list arrived.
    mockUseTemplates.mockReturnValue({ data: undefined })

    render(<IntakeFormsCard />)

    expect(screen.queryByText(EMPTY_STATE)).not.toBeInTheDocument()
  })

  it("lists each form with the state of its newest version", () => {
    render(<IntakeFormsCard />)

    expect(screen.getByText("Intake")).toBeInTheDocument()
    expect(screen.getByText(DRAFT_BADGE)).toBeInTheDocument()
  })

  it("shows the published state when the newest version is frozen", () => {
    mockUseTemplates.mockReturnValue({
      data: [{ ...TEMPLATE, versions: [TEMPLATE.versions[1]] }],
    })

    render(<IntakeFormsCard />)

    expect(screen.getByText(PUBLISHED_BADGE)).toBeInTheDocument()
  })

  it("opens the newest version when a form is opened", async () => {
    const user = userEvent.setup()
    render(<IntakeFormsCard />)

    await user.click(screen.getByRole("button", { name: "Intake" }))

    expect(mockUseVersion).toHaveBeenCalledWith("template-1", "version-2")
    expect(screen.getByRole("button", { name: "Version 1" })).toBeInTheDocument()
  })

  it("saving names the open version", async () => {
    const user = userEvent.setup()
    render(<IntakeFormsCard />)

    await user.click(screen.getByRole("button", { name: "Intake" }))
    await user.click(screen.getByRole("button", { name: "Save" }))

    expect(mockSaveItems).toHaveBeenCalledWith(
      expect.objectContaining({ templateId: "template-1", versionId: "version-2" })
    )
  })

  it("publishing names the open version", async () => {
    const user = userEvent.setup()
    render(<IntakeFormsCard />)

    await user.click(screen.getByRole("button", { name: "Intake" }))
    await user.click(screen.getByRole("button", { name: "Publish" }))

    expect(mockPublish).toHaveBeenCalledWith({
      templateId: "template-1",
      versionId: "version-2",
    })
  })

  it("a published version offers a new one instead of an editor", async () => {
    const user = userEvent.setup()
    mockUseVersion.mockReturnValue({
      data: { ...DRAFT, id: "version-1", version: 1, published_at: "2026-09-01T12:00:00Z" },
    })
    render(<IntakeFormsCard />)

    await user.click(screen.getByRole("button", { name: "Intake" }))

    await user.click(screen.getByRole("button", { name: "Start a new version" }))
    expect(mockCreateVersion).toHaveBeenCalledWith("template-1", expect.anything())
  })

  it("renames an open packet", async () => {
    const user = userEvent.setup()
    render(<IntakeFormsCard />)
    await user.click(screen.getByRole("button", { name: TEMPLATE.name }))

    const name = await screen.findByLabelText("Packet name")
    expect(screen.queryByRole("button", { name: "Save name" })).not.toBeInTheDocument()
    await user.clear(name)
    await user.type(name, "New client intake")
    await user.click(screen.getByRole("button", { name: "Save name" }))

    expect(mockUpdateTemplate).toHaveBeenCalledWith({
      id: TEMPLATE.id,
      data: { name: "New client intake" },
    })
  })

  it("sets the title clients see, and clears it when emptied", async () => {
    const user = userEvent.setup()
    mockUseTemplates.mockReturnValue({ data: [{ ...TEMPLATE, client_title: "Before your first visit" }] })
    render(<IntakeFormsCard />)
    await user.click(screen.getByRole("button", { name: TEMPLATE.name }))

    const title = await screen.findByLabelText("Title clients see")
    expect(title).toHaveValue("Before your first visit")
    // Nothing changed, nothing to save.
    expect(screen.queryByRole("button", { name: "Save title" })).not.toBeInTheDocument()

    await user.clear(title)
    await user.type(title, "  Yearly check-in ")
    await user.click(screen.getByRole("button", { name: "Save title" }))
    expect(mockUpdateTemplate).toHaveBeenLastCalledWith({
      id: TEMPLATE.id,
      data: { client_title: "Yearly check-in" },
    })

    // Emptied is an answer, not a mistake: it clears the title.
    await user.clear(title)
    await user.click(screen.getByRole("button", { name: "Save title" }))
    expect(mockUpdateTemplate).toHaveBeenLastCalledWith({
      id: TEMPLATE.id,
      data: { client_title: null },
    })
  })

  it("says a packet needs a name instead of saving an empty one", async () => {
    const user = userEvent.setup()
    render(<IntakeFormsCard />)
    await user.click(screen.getByRole("button", { name: TEMPLATE.name }))

    const name = await screen.findByLabelText("Packet name")
    await user.clear(name)
    await user.click(screen.getByRole("button", { name: "Save name" }))

    expect(mockUpdateTemplate).not.toHaveBeenCalled()
    expect(name).toHaveAttribute("aria-invalid", "true")
    expect(name).toHaveFocus()
    expect(screen.getByText("Give the packet a name.")).toBeInTheDocument()
  })

  it("adding a packet asks for one", async () => {
    const user = userEvent.setup()
    render(<IntakeFormsCard />)

    await user.click(screen.getByRole("button", { name: "Add a packet" }))

    expect(mockCreateTemplate).toHaveBeenCalledWith("New packet", expect.anything())
  })

  it("opens the packet a link names, even when the link arrives after the card renders", async () => {
    // An in-app link renders the card before the address changes: the first
    // render sees no ?packet=, the next one does. A read-once on first render
    // opened nothing on dev (the builder's "Open your packet").
    mockSearchParams.current = new URLSearchParams()
    const view = render(<IntakeFormsCard />)
    expect(screen.queryByLabelText("Packet name")).not.toBeInTheDocument()

    mockSearchParams.current = new URLSearchParams("packet=template-1")
    view.rerender(<IntakeFormsCard />)

    await waitFor(() => expect(screen.getByLabelText("Packet name")).toHaveValue("Intake"))
    expect(mockUseVersion).toHaveBeenCalledWith("template-1", "version-2")
  })

  describe("for a clinician who is not the owner or a practice admin", () => {
    beforeEach(() => {
      isPracticeAdmin = false
    })

    it("shows the packet's questions with nothing to change them", async () => {
      const user = userEvent.setup()
      render(<IntakeFormsCard />)

      expect(screen.getByText(PRACTICE_ADMIN_ONLY)).toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Add a packet" })).not.toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: "Intake" }))

      expect(screen.getByText("reason")).toBeInTheDocument()
      expect(screen.getByRole("button", { name: "Version 1" })).toBeInTheDocument()
      for (const name of ["Save", "Publish", "Add question", "Remove reason"]) {
        expect(screen.queryByRole("button", { name })).not.toBeInTheDocument()
      }
      expect(screen.queryByLabelText("Packet name")).not.toBeInTheDocument()
    })

    it("offers no new version of a published one", async () => {
      const user = userEvent.setup()
      mockUseVersion.mockReturnValue({
        data: { ...DRAFT, id: "version-1", version: 1, published_at: "2026-09-01T12:00:00Z" },
      })
      render(<IntakeFormsCard />)

      await user.click(screen.getByRole("button", { name: "Intake" }))

      expect(screen.queryByRole("button", { name: "Start a new version" })).not.toBeInTheDocument()
    })
  })
})
