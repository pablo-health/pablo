// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The weekly Drive copy card on Practice > Export, rendered from a mocked
 * status in each state, and the return from Google with a code or a refusal.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { ApiError } from "@/lib/api/client"
import type { DriveCopyStatus } from "@/lib/api/driveCopy"
import { formatDate } from "@/lib/dates"
import { DriveCopyCard } from "../DriveCopyCard"

let searchParams = new URLSearchParams()
const routerReplace = vi.fn()
const router = { replace: routerReplace, push: vi.fn() }

vi.mock("next/navigation", () => ({
  useRouter: () => router,
  useSearchParams: () => searchParams,
}))

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ user: { uid: "u1" }, loading: false, getIdToken: async () => "token" }),
}))

const getStatus = vi.fn<() => Promise<DriveCopyStatus>>()
const startConnect = vi.fn<(version: string) => Promise<string>>()
const completeConnect = vi.fn<(code: string, state: string) => Promise<DriveCopyStatus>>()
const disconnect = vi.fn<() => Promise<void>>()

vi.mock("@/lib/api/driveCopy", () => ({
  getDriveCopyStatus: () => getStatus(),
  startDriveCopyConnect: (version: string) => startConnect(version),
  completeDriveCopyConnect: (code: string, state: string) => completeConnect(code, state),
  disconnectDriveCopy: () => disconnect(),
}))

// Not the real statement: the card must show what the status carries.
const STATEMENT = "Statement as the deployment words it, version 7."
const LAST_SUCCESS = "2026-12-13T06:00:00+00:00"
const assign = vi.fn()

function status(overrides: Partial<DriveCopyStatus> = {}): DriveCopyStatus {
  return {
    available: true,
    connected: false,
    account_email: null,
    folder_url: null,
    last_success_at: null,
    last_run_at: null,
    status: "never_run",
    attestation: { version: "v7", text: STATEMENT },
    ...overrides,
  }
}

function connected(overrides: Partial<DriveCopyStatus> = {}): DriveCopyStatus {
  return status({
    connected: true,
    account_email: "admin@practice.example.test",
    folder_url: "https://drive.google.com/drive/folders/folder-1",
    ...overrides,
  })
}

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <DriveCopyCard />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  searchParams = new URLSearchParams()
  vi.stubGlobal("location", { ...window.location, pathname: "/dashboard/settings/export", assign })
  getStatus.mockResolvedValue(status())
  startConnect.mockResolvedValue("https://accounts.example.test/o/oauth2/auth?x=1")
  disconnect.mockResolvedValue(undefined)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("the card's states", () => {
  it("is not shown when the deployment does not offer the copy", async () => {
    getStatus.mockResolvedValue(status({ available: false, status: "off" }))
    renderCard()
    await waitFor(() => expect(getStatus).toHaveBeenCalled())
    expect(screen.queryByText("Weekly copy to Google Drive")).not.toBeInTheDocument()
  })

  it("not connected: says what it does and shows the statement from the status", async () => {
    renderCard()
    expect(await screen.findByRole("heading", { name: "Weekly copy to Google Drive" })).toBeVisible()
    expect(
      screen.getByText(
        "Every week, a copy of everything in this practice goes to a folder in your Google Workspace Drive.",
      ),
    ).toBeVisible()
    expect(screen.getByRole("checkbox", { name: STATEMENT })).not.toBeChecked()
    expect(screen.getByRole("button", { name: "Connect Google Drive" })).toBeEnabled()
    expect(screen.queryByText(/Copies go to/)).not.toBeInTheDocument()
  })

  it("connected, never run: where copies go, and the first copy is ahead", async () => {
    getStatus.mockResolvedValue(connected())
    renderCard()
    const folder = await screen.findByRole("link", { name: "the Pablo practice copies folder" })
    expect(folder).toHaveAttribute("href", "https://drive.google.com/drive/folders/folder-1")
    expect(folder.closest("p")).toHaveTextContent(
      "Copies go to the Pablo practice copies folder in admin@practice.example.test.",
    )
    expect(screen.getByText("First copy: this weekend")).toBeVisible()
    expect(screen.queryByText(/Last copy/)).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Connect Google Drive" })).not.toBeInTheDocument()
  })

  it("ok: the date of the last copy that landed", async () => {
    getStatus.mockResolvedValue(
      connected({ status: "ok", last_success_at: LAST_SUCCESS, last_run_at: LAST_SUCCESS }),
    )
    renderCard()
    expect(await screen.findByText(`Last copy: ${formatDate(LAST_SUCCESS)}`)).toBeVisible()
    expect(screen.queryByText("First copy: this weekend")).not.toBeInTheDocument()
  })

  it("ok with no copy on record claims none", async () => {
    getStatus.mockResolvedValue(connected({ status: "ok", last_run_at: LAST_SUCCESS }))
    renderCard()
    await screen.findByText(/Copies go to/)
    expect(screen.queryByText(/Last copy/)).not.toBeInTheDocument()
    expect(screen.queryByText(/First copy/)).not.toBeInTheDocument()
  })

  it("failing: the last copy didn't finish, and the last one that did", async () => {
    getStatus.mockResolvedValue(
      connected({ status: "failing", last_success_at: LAST_SUCCESS, last_run_at: "2026-12-19T06:00:00Z" }),
    )
    renderCard()
    expect(await screen.findByText("The last copy didn't finish.")).toBeVisible()
    expect(screen.getByText(`Last complete copy: ${formatDate(LAST_SUCCESS)}`)).toBeVisible()
    expect(screen.queryByText(/^Last copy:/)).not.toBeInTheDocument()
  })

  it("reconnect needed: says so, and connecting again replaces the withdrawn grant", async () => {
    getStatus.mockResolvedValue(connected({ status: "reconnect_needed", last_run_at: LAST_SUCCESS }))
    renderCard()
    expect(await screen.findByText("Reconnect Google Drive to keep weekly copies going.")).toBeVisible()
    await userEvent.click(screen.getByRole("checkbox", { name: STATEMENT }))
    await userEvent.click(screen.getByRole("button", { name: "Connect Google Drive" }))
    await waitFor(() => expect(assign).toHaveBeenCalled())
    expect(disconnect).toHaveBeenCalledOnce()
    expect(disconnect.mock.invocationCallOrder[0]).toBeLessThan(
      startConnect.mock.invocationCallOrder[0],
    )
  })
})

describe("connecting", () => {
  it("an unticked box says what is missing and sends nobody to Google", async () => {
    renderCard()
    await userEvent.click(await screen.findByRole("button", { name: "Connect Google Drive" }))
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Tick the box to confirm your agreement with Google.",
    )
    expect(screen.getByRole("checkbox", { name: STATEMENT })).toHaveFocus()
    expect(startConnect).not.toHaveBeenCalled()

    await userEvent.click(screen.getByRole("checkbox", { name: STATEMENT }))
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })

  it("a ticked box sends the statement's version and goes to Google", async () => {
    renderCard()
    await userEvent.click(await screen.findByRole("checkbox", { name: STATEMENT }))
    await userEvent.click(screen.getByRole("button", { name: "Connect Google Drive" }))
    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith("https://accounts.example.test/o/oauth2/auth?x=1"),
    )
    expect(startConnect).toHaveBeenCalledWith("v7")
    expect(disconnect).not.toHaveBeenCalled()
  })

  it("a refusal for the security key is said plainly", async () => {
    startConnect.mockRejectedValue(new ApiError("HARDWARE_KEY_REQUIRED", "no", undefined, 403))
    renderCard()
    await userEvent.click(await screen.findByRole("checkbox", { name: STATEMENT }))
    await userEvent.click(screen.getByRole("button", { name: "Connect Google Drive" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Sign in with your security key to connect Google Drive.",
    )
    expect(assign).not.toHaveBeenCalled()
  })

  it("someone who does not run the practice is told who can connect", async () => {
    startConnect.mockRejectedValue(new ApiError("NOT_PRACTICE_ADMIN", "no", undefined, 403))
    renderCard()
    await userEvent.click(await screen.findByRole("checkbox", { name: STATEMENT }))
    await userEvent.click(screen.getByRole("button", { name: "Connect Google Drive" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Only the practice owner or a practice admin can connect Google Drive.",
    )
  })

  it("a changed agreement unticks the box so the new text is read", async () => {
    startConnect.mockRejectedValue(
      new ApiError("ATTESTATION_OUTDATED", "outdated", undefined, 422),
    )
    renderCard()
    await userEvent.click(await screen.findByRole("checkbox", { name: STATEMENT }))
    await userEvent.click(screen.getByRole("button", { name: "Connect Google Drive" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The agreement has changed. Read it again and tick the box.",
    )
    expect(screen.getByRole("checkbox", { name: STATEMENT })).not.toBeChecked()
    expect(assign).not.toHaveBeenCalled()
  })

  it("already connected elsewhere: shows the connection, with no error", async () => {
    startConnect.mockRejectedValue(new ApiError("ALREADY_CONNECTED", "connected", undefined, 409))
    renderCard()
    await userEvent.click(await screen.findByRole("checkbox", { name: STATEMENT }))
    getStatus.mockResolvedValue(connected())
    await userEvent.click(screen.getByRole("button", { name: "Connect Google Drive" }))
    expect(await screen.findByText(/Copies go to/)).toBeVisible()
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })
})

describe("disconnecting", () => {
  it("asks first, says copies stay, then disconnects", async () => {
    getStatus.mockResolvedValue(connected({ status: "ok", last_success_at: LAST_SUCCESS }))
    renderCard()
    await userEvent.click(await screen.findByRole("button", { name: "Disconnect" }))
    expect(screen.getByText(/Copies already in your Drive stay there\./)).toBeVisible()
    expect(disconnect).not.toHaveBeenCalled()

    getStatus.mockResolvedValue(status())
    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }))
    await waitFor(() => expect(disconnect).toHaveBeenCalledOnce())
    expect(await screen.findByRole("button", { name: "Connect Google Drive" })).toBeVisible()
  })

  it("keeping it connected changes nothing", async () => {
    getStatus.mockResolvedValue(connected())
    renderCard()
    await userEvent.click(await screen.findByRole("button", { name: "Disconnect" }))
    await userEvent.click(screen.getByRole("button", { name: "Keep it connected" }))
    expect(disconnect).not.toHaveBeenCalled()
    expect(screen.queryByText(/stay there/)).not.toBeInTheDocument()
  })
})

describe("coming back from Google", () => {
  it("spends the code once and shows where copies will go", async () => {
    searchParams = new URLSearchParams({ code: "code-1", state: "signed-state" })
    completeConnect.mockResolvedValue(connected())
    renderCard()
    expect(await screen.findByText("First copy: this weekend")).toBeVisible()
    expect(completeConnect).toHaveBeenCalledExactlyOnceWith("code-1", "signed-state")
    expect(routerReplace).toHaveBeenCalledWith("/dashboard/settings/export")
  })

  it("a personal Google account is refused with the Workspace message", async () => {
    searchParams = new URLSearchParams({ code: "code-2", state: "s" })
    completeConnect.mockRejectedValue(
      new ApiError("WORKSPACE_ACCOUNT_REQUIRED", "This needs a Google Workspace account", undefined, 422),
    )
    renderCard()
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This needs a Google Workspace account. A personal Gmail account can't hold practice records.",
    )
    expect(screen.getByRole("button", { name: "Connect Google Drive" })).toBeVisible()
    expect(screen.queryByText(/Copies go to/)).not.toBeInTheDocument()
    await waitFor(() => expect(routerReplace).toHaveBeenCalled())
  })

  it("a refusal on the return from Google says who can connect", async () => {
    searchParams = new URLSearchParams({ code: "code-3", state: "s" })
    completeConnect.mockRejectedValue(new ApiError("NOT_PRACTICE_ADMIN", "no", undefined, 403))
    renderCard()
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Only the practice owner or a practice admin can connect Google Drive.",
    )
  })

  it("cancelling at Google spends nothing and says it wasn't connected", async () => {
    searchParams = new URLSearchParams({ error: "access_denied" })
    renderCard()
    expect(await screen.findByRole("alert")).toHaveTextContent("Google Drive wasn't connected.")
    expect(completeConnect).not.toHaveBeenCalled()
  })
})
