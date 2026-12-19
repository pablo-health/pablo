// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { ClientMergeBanner } from "../merge/ClientMergeBanner"
import { ToastProvider } from "@/components/ui/Toast"
import * as mergeApi from "@/lib/api/clientMerge"
import type { MergeRecord } from "@/lib/api/clientMerge"
import { ApiError } from "@/lib/api/client"

vi.mock("@/lib/auth-context", () => ({ useAuth: () => ({ loading: false }) }))
vi.mock("@/lib/api/clientMerge")

const OPEN: MergeRecord = {
  merge_id: "m1",
  survivor_id: "older",
  merged_id: "newer",
  merged_by: "u1",
  merged_at: "2026-12-01T15:00:00Z",
  state: "done",
  undone_at: null,
  undo_until: "2026-12-31T15:00:00Z",
}

function renderBanner(isOwner: boolean, merges: MergeRecord[] = [OPEN], arrived = false) {
  vi.mocked(mergeApi.fetchMerges).mockResolvedValue(merges)
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <ClientMergeBanner patientId="older" isOwner={isOwner} arrivedFromMerged={arrived} />
      </ToastProvider>
    </QueryClientProvider>,
  )
}

describe("ClientMergeBanner", () => {
  beforeEach(() => vi.clearAllMocks())

  it("tells the owner until when the merge can be undone, and offers the undo", async () => {
    renderBanner(true)
    const banner = await screen.findByTestId("client-merge-banner")
    expect(banner).toHaveTextContent(/^Another record was merged into this one on December 1, 2026\. You can undo this until December 31, 2026\./)
    expect(screen.getByRole("button", { name: "Undo merge" })).toBeInTheDocument()
  })

  it("shows anyone but the owner only when it was merged", async () => {
    renderBanner(false)
    const banner = await screen.findByTestId("client-merge-banner")
    expect(banner).toHaveTextContent(/^Another record was merged into this one on December 1, 2026\.$/)
    expect(screen.queryByRole("button", { name: "Undo merge" })).toBeNull()
  })

  it("drops the undo once it has closed", async () => {
    renderBanner(true, [{ ...OPEN, undo_until: null }])
    const banner = await screen.findByTestId("client-merge-banner")
    expect(banner).toHaveTextContent(/^Another record was merged into this one on December 1, 2026\.$/)
    expect(screen.queryByRole("button", { name: "Undo merge" })).toBeNull()
  })

  it("shows only the date once the 30 days are over", async () => {
    renderBanner(true, [{ ...OPEN, merged_at: "2026-10-01T15:00:00Z", undo_until: null }])
    const banner = await screen.findByTestId("client-merge-banner")
    expect(banner).toHaveTextContent(/^Another record was merged into this one on October 1, 2026\.$/)
    expect(screen.queryByRole("button", { name: "Undo merge" })).toBeNull()
  })

  it("shows nothing for an undone merge or on the record merged away", async () => {
    renderBanner(true, [{ ...OPEN, state: "undone", undo_until: null }, { ...OPEN, survivor_id: "x" }])
    await vi.waitFor(() => expect(mergeApi.fetchMerges).toHaveBeenCalled())
    expect(screen.queryByTestId("client-merge-banner")).toBeNull()
  })

  it("says so when the viewer came from the merged-away record", async () => {
    renderBanner(false, [OPEN], true)
    expect(await screen.findByTestId("client-merge-banner")).toHaveTextContent(
      /^The record you opened was merged into this one on December 1, 2026\.$/,
    )
  })

  it("lists what stays on the chart and what was edited, then undoes", async () => {
    vi.mocked(mergeApi.fetchUndoPreview).mockResolvedValue({
      merge_id: "m1",
      added_since: { notes: 2, appointments: 1, audit_like_table: 4 },
      carried: {},
      kept_edits: ["phone", "city", "postal_code"],
    })
    vi.mocked(mergeApi.undoMerge).mockResolvedValue({})
    const user = userEvent.setup()
    renderBanner(true)
    await user.click(await screen.findByRole("button", { name: "Undo merge" }))

    const dialog = await screen.findByTestId("client-merge-undo")
    expect(dialog).toHaveTextContent("This separates the two records again.")
    expect(
      await screen.findByText("Added since the merge, staying here: 2 notes, 1 appointment."),
    ).toBeInTheDocument()
    expect(
      screen.getByText("Edited since the merge, keeping the edits: phone, address."),
    ).toBeInTheDocument()

    const undo = screen.getAllByRole("button", { name: "Undo merge" }).at(-1)!
    await user.click(undo)
    expect(mergeApi.undoMerge).toHaveBeenCalledWith("m1")
    expect(await screen.findByText("Merge undone.")).toBeInTheDocument()
  })

  it("names the owner when the server refuses the undo as forbidden", async () => {
    vi.mocked(mergeApi.fetchUndoPreview).mockResolvedValue({
      merge_id: "m1",
      added_since: {},
      carried: {},
      kept_edits: [],
    })
    vi.mocked(mergeApi.undoMerge).mockRejectedValue(new ApiError("FORBIDDEN", "x", {}, 403))
    const user = userEvent.setup()
    renderBanner(true)
    await user.click(await screen.findByRole("button", { name: "Undo merge" }))
    await screen.findByTestId("client-merge-undo")
    await user.click(screen.getAllByRole("button", { name: "Undo merge" }).at(-1)!)
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Only the practice owner can undo a merge.",
    )
  })
})
