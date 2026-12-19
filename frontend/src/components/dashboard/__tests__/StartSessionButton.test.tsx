// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { renderWithProviders } from "@/test/renderWithProviders"
import type { AiConsentRecord } from "@/types/aiConsent"
import { StartSessionButton } from "../StartSessionButton"

function renderButton(appointmentId = "appt-1") {
  return renderWithProviders(
    <StartSessionButton appointmentId={appointmentId} patientId="patient-1" />,
  )
}

const fetchAiNotesConsentSetting = vi.hoisted(() => vi.fn())
const fetchAiConsent = vi.hoisted(() => vi.fn())
const recordAiConsent = vi.hoisted(() => vi.fn())

vi.mock("@/lib/api/aiConsent", () => ({
  fetchAiNotesConsentSetting: (...args: unknown[]) => fetchAiNotesConsentSetting(...args),
  fetchAiConsent: (...args: unknown[]) => fetchAiConsent(...args),
  recordAiConsent: (...args: unknown[]) => recordAiConsent(...args),
}))

function practiceAsks(asks: boolean, { verbal = true }: { verbal?: boolean } = {}) {
  fetchAiNotesConsentSetting.mockResolvedValue({
    ask_clients_about_ai_notes: asks,
    accept_verbal_ai_notes_consent: verbal,
    audio_retention_days: 365,
    can_change: true,
  })
}

function answerOnFile(
  decision: "consented" | "declined" | null,
  source: "clinician" | "intake_form" = "clinician",
): AiConsentRecord {
  const current =
    decision === null
      ? null
      : {
          id: "entry-1",
          decision,
          effective_on: "2026-09-14",
          source,
          recorded_by_name: "Sam Lee",
          recorded_at: "2026-09-14T15:00:00Z",
        }
  const record = { current, history: current ? [current] : [] }
  fetchAiConsent.mockResolvedValue(record)
  return record
}

function historyOnFile(
  answers: ReadonlyArray<readonly ["consented" | "declined", "clinician" | "intake_form"]>,
): void {
  const history = answers.map(([decision, source], i) => ({
    id: `entry-${i + 1}`,
    decision,
    effective_on: "2026-09-14",
    source,
    recorded_by_name: "Sam Lee",
    recorded_at: `2026-09-14T15:0${i}:00Z`,
  }))
  fetchAiConsent.mockResolvedValue({ current: history.at(-1) ?? null, history })
}

beforeEach(() => {
  practiceAsks(false)
  answerOnFile(null)
})

const createLaunchIntent = vi.hoisted(() => vi.fn())
const clickThroughAnchor = vi.hoisted(() => vi.fn())
const armNoHandoffFallback = vi.hoisted(() =>
  vi.fn((_onNoHandoff: () => void): (() => void) => () => {}),
)

vi.mock("@/lib/api/devices", () => ({
  createLaunchIntent: (...args: unknown[]) => createLaunchIntent(...args),
}))

vi.mock("@/lib/companionLaunch", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/companionLaunch")>()
  return {
    ...actual,
    clickThroughAnchor: (...args: unknown[]) => clickThroughAnchor(...args),
    armNoHandoffFallback: (onNoHandoff: () => void) =>
      armNoHandoffFallback(onNoHandoff),
  }
})

afterEach(() => {
  vi.clearAllMocks()
})

describe("StartSessionButton", () => {
  it("prefetches the launch intent on hover and exposes it as the anchor href", async () => {
    createLaunchIntent.mockResolvedValue({
      intent_id: "intent-abc",
      launch_url: "https://app.pablo.health/launch/intent-abc",
      expires_in: 180,
    })
    const user = userEvent.setup()

    renderButton("appt-1")
    const link = screen.getByRole("link", { name: /start session/i })
    // Inert until prefetched — no Universal Link href yet.
    expect(link).toHaveAttribute("href", "#")

    await user.hover(link)

    expect(createLaunchIntent).toHaveBeenCalledWith("appt-1", {})
    await waitFor(() =>
      expect(link).toHaveAttribute(
        "href",
        "https://app.pablo.health/launch/intent-abc",
      ),
    )
  })

  it("arms the no-handoff fallback on a real anchor click without re-POSTing", async () => {
    createLaunchIntent.mockResolvedValue({
      intent_id: "intent-abc",
      launch_url: "https://app.pablo.health/launch/intent-abc",
      expires_in: 180,
    })
    const user = userEvent.setup()

    renderButton("appt-1")
    const link = screen.getByRole("link", { name: /start session/i })

    // Hover prefetches; the click then drives the real (verified-link) anchor.
    await user.hover(link)
    await waitFor(() => expect(link).not.toHaveAttribute("href", "#"))
    await user.click(link)

    // The verified link is the anchor's own default navigation — we do NOT
    // synthesize a click for it; we only arm the legacy fallback timer.
    expect(armNoHandoffFallback).toHaveBeenCalledTimes(1)
    // Exactly one intent issued — the prefetched one is reused.
    expect(createLaunchIntent).toHaveBeenCalledTimes(1)
  })

  it("falls back to the legacy scheme with the SAME intent when no handoff happens", async () => {
    createLaunchIntent.mockResolvedValue({
      intent_id: "intent-xyz",
      launch_url: "https://dev.pablo.health/launch/intent-xyz",
      expires_in: 180,
    })
    const user = userEvent.setup()

    renderButton("appt-2")
    const link = screen.getByRole("link", { name: /start session/i })

    await user.hover(link)
    await waitFor(() => expect(link).not.toHaveAttribute("href", "#"))
    await user.click(link)

    // Simulate the no-handoff timer elapsing by invoking the callback the
    // component handed to armNoHandoffFallback.
    const onNoHandoff = armNoHandoffFallback.mock.calls[0][0] as () => void
    onNoHandoff()

    expect(clickThroughAnchor).toHaveBeenLastCalledWith(
      "pablohealth://session/start?intent=intent-xyz",
    )
    // Exactly one intent issued — the fallback reuses it, never re-POSTs.
    expect(createLaunchIntent).toHaveBeenCalledTimes(1)
  })

  it("does not orphan the fallback timer on a rapid second click", async () => {
    createLaunchIntent.mockResolvedValue({
      intent_id: "intent-xyz",
      launch_url: "https://dev.pablo.health/launch/intent-xyz",
      expires_in: 180,
    })
    const cleanup = vi.fn()
    armNoHandoffFallback.mockReturnValue(cleanup)
    const user = userEvent.setup()

    renderButton("appt-2")
    const link = screen.getByRole("link", { name: /start session/i })

    await user.hover(link)
    await waitFor(() => expect(link).not.toHaveAttribute("href", "#"))
    await user.click(link)
    // A second click while the no-handoff window is still open is a no-op:
    // no new fallback armed, no new intent issued.
    await user.click(link)

    expect(armNoHandoffFallback).toHaveBeenCalledTimes(1)
    expect(createLaunchIntent).toHaveBeenCalledTimes(1)
    expect(cleanup).not.toHaveBeenCalled()
  })

  it("a click while the hover's intent is still in flight waits for it and hands off", async () => {
    let issue: (value: unknown) => void = () => {}
    createLaunchIntent.mockReturnValue(new Promise((resolve) => (issue = resolve)))
    const user = userEvent.setup()

    renderButton("appt-1")
    const link = screen.getByRole("link", { name: /start session/i })
    await user.hover(link)
    await user.click(link)
    issue({
      intent_id: "intent-late",
      launch_url: "https://app.pablo.health/launch/intent-late",
      expires_in: 180,
    })

    await waitFor(() =>
      expect(clickThroughAnchor).toHaveBeenCalledWith(
        "https://app.pablo.health/launch/intent-late",
      ),
    )
    expect(createLaunchIntent).toHaveBeenCalledTimes(1)
  })

  it("does nothing destructive when intent issuance fails on click", async () => {
    createLaunchIntent.mockRejectedValue(new Error("flag off"))
    const user = userEvent.setup()

    renderButton("appt-3")
    const link = screen.getByRole("link", { name: /start session/i })

    // No hover prefetch — fetch-on-click path, which rejects.
    await user.click(link)

    expect(clickThroughAnchor).not.toHaveBeenCalled()
    expect(armNoHandoffFallback).not.toHaveBeenCalled()
    // Anchor stays inert (still '#') and re-armable for a retry.
    expect(link).toHaveAttribute("href", "#")
    expect(link).not.toHaveAttribute("aria-disabled", "true")
  })
})

describe("StartSessionButton and the client's answer about AI-assisted notes", () => {
  const LAUNCH_URL = "https://app.pablo.health/launch/intent-abc"
  const ASK_URL = "https://app.pablo.health/launch/intent-ask"

  function issueAskingIntent(asking: () => Promise<unknown>) {
    createLaunchIntent.mockImplementation(
      (_appointmentId: string, options?: { askConsentOnRecording?: boolean }) =>
        options?.askConsentOnRecording
          ? asking()
          : Promise.resolve({ intent_id: "intent-abc", launch_url: LAUNCH_URL, expires_in: 180 }),
    )
  }
  const askingIntent = () =>
    Promise.resolve({ intent_id: "intent-ask", launch_url: ASK_URL, expires_in: 180 })

  beforeEach(() => {
    issueAskingIntent(askingIntent)
  })

  async function clickStart() {
    const user = userEvent.setup()
    renderButton()
    await user.click(screen.getByRole("link", { name: /start session/i }))
    return user
  }

  it("says a declined client declined, links to the chart, and does not hand off", async () => {
    practiceAsks(true)
    answerOnFile("declined")

    await clickStart()

    const dialog = await screen.findByRole("dialog", { name: "AI-assisted notes declined" })
    expect(dialog).toHaveTextContent(
      "This client declined AI-assisted notes on Sep 14, 2026.",
    )
    expect(within(dialog).getByRole("link", { name: "Open chart" })).toHaveAttribute(
      "href",
      "/dashboard/patients/patient-1",
    )
    expect(
      within(dialog).queryByRole("button", { name: "Start recording and ask" }),
    ).toBeNull()
    expect(clickThroughAnchor).not.toHaveBeenCalled()
    expect(armNoHandoffFallback).not.toHaveBeenCalled()
  })

  it("with nothing on file offers only 'Start recording and ask' and 'Don't record'", async () => {
    practiceAsks(true)
    answerOnFile(null)

    await clickStart()

    const dialog = await screen.findByRole("dialog", { name: "No consent for AI-assisted notes" })
    expect(dialog).toHaveTextContent("You'll see what to read aloud once recording starts.")
    expect(
      within(dialog).getByRole("button", { name: "Start recording and ask" }),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole("button", { name: "Don't record" })).toBeInTheDocument()
    expect(within(dialog).getAllByRole("button")).toHaveLength(3) // the two, and the close X
    // The script opens by saying recording has started, so it is not shown before.
    expect(dialog).not.toHaveTextContent(/started recording/i)
    expect(clickThroughAnchor).not.toHaveBeenCalled()
  })

  it("'Start recording and ask' hands off an intent that says to ask on the recording, writing nothing", async () => {
    practiceAsks(true)
    answerOnFile(null)

    const user = await clickStart()
    const dialog = await screen.findByRole("dialog", { name: "No consent for AI-assisted notes" })
    await user.click(within(dialog).getByRole("button", { name: "Start recording and ask" }))

    await waitFor(() => expect(clickThroughAnchor).toHaveBeenCalledWith(ASK_URL))
    expect(createLaunchIntent).toHaveBeenCalledWith("appt-1", { askConsentOnRecording: true })
    expect(recordAiConsent).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  })

  it("'Start recording and ask' waits for its intent when the click beats it", async () => {
    practiceAsks(true)
    answerOnFile(null)
    let issue: (value: unknown) => void = () => {}
    const late = new Promise((resolve) => (issue = resolve))
    issueAskingIntent(() => late)

    const user = await clickStart()
    const dialog = await screen.findByRole("dialog", { name: "No consent for AI-assisted notes" })
    await user.click(within(dialog).getByRole("button", { name: "Start recording and ask" }))
    expect(clickThroughAnchor).not.toHaveBeenCalled()

    issue({ intent_id: "intent-ask", launch_url: ASK_URL, expires_in: 180 })
    await waitFor(() => expect(clickThroughAnchor).toHaveBeenCalledWith(ASK_URL))
  })

  it("'Start recording and ask' still hands off when its own intent cannot be issued", async () => {
    practiceAsks(true)
    answerOnFile(null)
    issueAskingIntent(() => Promise.reject(new Error("network")))

    const user = await clickStart()
    const dialog = await screen.findByRole("dialog", { name: "No consent for AI-assisted notes" })
    await user.click(within(dialog).getByRole("button", { name: "Start recording and ask" }))

    await waitFor(() => expect(clickThroughAnchor).toHaveBeenCalledWith(LAUNCH_URL))
  })

  it("does not issue an asking intent for a client already asked", async () => {
    practiceAsks(true)
    answerOnFile("consented")

    await clickStart()

    await waitFor(() => expect(armNoHandoffFallback).toHaveBeenCalledTimes(1))
    expect(createLaunchIntent).not.toHaveBeenCalledWith("appt-1", { askConsentOnRecording: true })
  })

  it("'Don't record' closes without handing off or writing", async () => {
    practiceAsks(true)
    answerOnFile(null)

    const user = await clickStart()
    const dialog = await screen.findByRole("dialog", { name: "No consent for AI-assisted notes" })
    await user.click(within(dialog).getByRole("button", { name: "Don't record" }))

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(clickThroughAnchor).not.toHaveBeenCalled()
    expect(recordAiConsent).not.toHaveBeenCalled()
  })

  it("hands off with no prompt when the practice does not ask, even for a decline", async () => {
    practiceAsks(false)
    answerOnFile("declined")

    await clickStart()

    // Handed off by the anchor's own navigation, with the fallback armed.
    await waitFor(() => expect(armNoHandoffFallback).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole("dialog")).toBeNull()
    // The client's answer is not even read.
    expect(fetchAiConsent).not.toHaveBeenCalled()
  })

  it("hands off with no prompt for a client who agreed", async () => {
    practiceAsks(true)
    answerOnFile("consented")

    await clickStart()

    await waitFor(() => expect(armNoHandoffFallback).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  describe("when the practice waits for the signed form", () => {
    it.each([
      ["nothing on file", null],
      ["a spoken yes on the chart", "clinician"],
    ] as const)("with %s, points to the chart and does not hand off", async (_name, source) => {
      practiceAsks(true, { verbal: false })
      if (source) answerOnFile("consented", source)

      await clickStart()

      const dialog = await screen.findByRole("dialog", { name: "No signed consent on file yet" })
      expect(dialog).toHaveTextContent(
        "Recording starts once this client's signed AI notes consent form is accepted on their chart.",
      )
      expect(dialog).not.toHaveTextContent(/not signed/i)
      expect(within(dialog).getByRole("link", { name: "Open chart" })).toHaveAttribute(
        "href",
        "/dashboard/patients/patient-1",
      )
      expect(within(dialog).queryByRole("button", { name: "Start recording and ask" })).toBeNull()
      expect(clickThroughAnchor).not.toHaveBeenCalled()
      expect(armNoHandoffFallback).not.toHaveBeenCalled()
    })

    it("hands off with no prompt once the signed form says yes", async () => {
      practiceAsks(true, { verbal: false })
      answerOnFile("consented", "intake_form")

      await clickStart()

      await waitFor(() => expect(armNoHandoffFallback).toHaveBeenCalledTimes(1))
      expect(screen.queryByRole("dialog")).toBeNull()
    })

    it("hands off when a spoken yes on the chart follows the signed form's yes", async () => {
      practiceAsks(true, { verbal: false })
      historyOnFile([
        ["consented", "intake_form"],
        ["consented", "clinician"],
      ])

      await clickStart()

      await waitFor(() => expect(armNoHandoffFallback).toHaveBeenCalledTimes(1))
      expect(screen.queryByRole("dialog")).toBeNull()
    })

    it("waits for a new signed form once a decline follows the signed one", async () => {
      practiceAsks(true, { verbal: false })
      historyOnFile([
        ["consented", "intake_form"],
        ["declined", "clinician"],
        ["consented", "clinician"],
      ])

      await clickStart()

      expect(
        await screen.findByRole("dialog", { name: "No signed consent on file yet" }),
      ).toBeVisible()
      expect(armNoHandoffFallback).not.toHaveBeenCalled()
    })

    it("still names a decline as one", async () => {
      practiceAsks(true, { verbal: false })
      answerOnFile("declined", "intake_form")

      await clickStart()

      expect(await screen.findByRole("dialog", { name: "AI-assisted notes declined" })).toBeVisible()
    })
  })
})
