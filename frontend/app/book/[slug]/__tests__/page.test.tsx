// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import PublicBookingPage from "../page"

vi.mock("next/image", () => ({
  default: ({ src, alt, ...props }: { src: string; alt: string; [k: string]: unknown }) => (
    // eslint-disable-next-line @next/next/no-img-element
    <img src={src} alt={alt} {...props} />
  ),
}))

const CAPTCHA_FAILED_MESSAGE = "Verification failed. Please refresh and try again."
const NOT_ACCEPTING_MESSAGE =
  "This practice isn't accepting online bookings right now. Please contact them directly."

const CARD = {
  slug: "test-link",
  host_name: "Test Therapist",
  title: "Intro call",
  description: "A get-to-know-you call.",
  duration_minutes: 30,
  accepts_insurance: true,
}

const SLOTS = {
  date: "2026-09-02",
  slots: [{ start: "2026-09-02T09:30:00Z", end: "2026-09-02T10:00:00Z" }],
  configured: true,
}

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: () => Promise.resolve(body),
  } as Response
}

function mockFetch(opts: {
  captchaSiteKey?: string | null
  acceptsInsurance?: boolean
  bookableThrough?: string | null
  postStatus?: number
  postBody?: unknown
}) {
  const calls: { url: string; init?: RequestInit }[] = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString()
    calls.push({ url, init })
    if (url.includes("/bookings") && init?.method === "POST") {
      return jsonResponse(
        opts.postBody ?? {
          host_name: CARD.host_name,
          title: CARD.title,
          start_at: SLOTS.slots[0].start,
          end_at: SLOTS.slots[0].end,
          duration_minutes: CARD.duration_minutes,
        },
        opts.postStatus ?? 201,
      )
    }
    if (url.includes("/slots")) {
      return jsonResponse(SLOTS)
    }
    if (url.includes("/booking-links/")) {
      return jsonResponse({
        ...CARD,
        captcha_site_key: opts.captchaSiteKey ?? null,
        accepts_insurance: opts.acceptsInsurance ?? CARD.accepts_insurance,
        bookable_through: opts.bookableThrough ?? null,
      })
    }
    return jsonResponse({})
  })
  return { fetchMock, calls }
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <PublicBookingPage params={Promise.resolve({ slug: "test-link" })} />
    </QueryClientProvider>,
  )
}

async function fillAndSelectSlot() {
  const slotButton = await screen.findByRole("button", { name: /9:30 AM/i })
  await userEvent.click(slotButton)
  await userEvent.type(screen.getByLabelText(/first name/i), "Jane")
  await userEvent.type(screen.getByLabelText(/last name/i), "Roe")
  await userEvent.type(screen.getByLabelText(/email/i), "jane@example.com")
}

describe("PublicBookingPage — pending confirmation", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it("renders the check-your-email copy and hides the .ics button when a hold is pending", async () => {
    const { fetchMock } = mockFetch({
      postBody: {
        host_name: CARD.host_name,
        title: CARD.title,
        start_at: SLOTS.slots[0].start,
        end_at: SLOTS.slots[0].end,
        duration_minutes: CARD.duration_minutes,
        status: "pending_confirmation",
      },
      postStatus: 201,
    })
    vi.stubGlobal("fetch", fetchMock)

    renderPage()
    await fillAndSelectSlot()
    await userEvent.click(screen.getByRole("button", { name: /confirm booking/i }))

    await waitFor(() => {
      expect(
        screen.getByText(/check your email to confirm.*your hold expires in 15 minutes/i),
      ).toBeInTheDocument()
    })
    expect(screen.queryByRole("button", { name: /add to calendar/i })).not.toBeInTheDocument()
  })
})

describe("PublicBookingPage — availability errors", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it("shows a practice-wide message and no slot grid when the host hasn't configured availability", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString()
      if (url.includes("/slots")) {
        return jsonResponse({ date: "2026-09-02", slots: [], configured: false })
      }
      if (url.includes("/booking-links/")) {
        return jsonResponse({ ...CARD, captcha_site_key: null })
      }
      return jsonResponse({})
    })
    vi.stubGlobal("fetch", fetchMock)

    renderPage()

    await waitFor(() => {
      expect(
        screen.getByText(
          /this host hasn.t published their availability yet\. please contact them directly to schedule/i,
        ),
      ).toBeInTheDocument()
    })
    expect(screen.queryByRole("button", { name: /9:30 AM/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/pick a day/i)).not.toBeInTheDocument()
  })

  it("renders the too-many-requests copy and a retry affordance on a 429 slots response", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString()
      if (url.includes("/slots")) {
        return jsonResponse({ error: { code: "RATE_LIMITED" } }, 429)
      }
      if (url.includes("/booking-links/")) {
        return jsonResponse({ ...CARD, captcha_site_key: null })
      }
      return jsonResponse({})
    })
    vi.stubGlobal("fetch", fetchMock)

    renderPage()

    await waitFor(() => {
      expect(
        screen.getByText(/too many requests\. please wait a moment and try again\./i),
      ).toBeInTheDocument()
    })
    expect(screen.getByRole("button", { name: /try again/i })).toBeInTheDocument()
  })
})

describe("PublicBookingPage — insurance", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it("offers the insurance fields when the practice takes insurance", async () => {
    vi.stubGlobal("fetch", mockFetch({ acceptsInsurance: true }).fetchMock)

    renderPage()
    await fillAndSelectSlot()
    await userEvent.click(screen.getByLabelText(/use insurance/i))

    expect(screen.getByLabelText(/insurance company/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/member id/i)).toBeInTheDocument()
  })

  it("hides the insurance checkbox and fields when the practice takes none", async () => {
    vi.stubGlobal("fetch", mockFetch({ acceptsInsurance: false }).fetchMock)

    renderPage()
    await fillAndSelectSlot()

    expect(screen.queryByLabelText(/use insurance/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/insurance company/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/member id/i)).not.toBeInTheDocument()
  })
})

describe("PublicBookingPage — CAPTCHA", () => {
  beforeEach(() => {
    delete (window as { turnstile?: unknown }).turnstile
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it("renders no widget container and submits normally when the card has no site key", async () => {
    const { fetchMock } = mockFetch({ captchaSiteKey: null })
    vi.stubGlobal("fetch", fetchMock)

    renderPage()
    await fillAndSelectSlot()

    const form = screen.getByRole("button", { name: /confirm booking/i }).closest("form")!
    expect(within(form).queryByRole("button", { name: /confirm booking/i })).not.toBeDisabled()

    await userEvent.click(screen.getByRole("button", { name: /confirm booking/i }))

    await waitFor(() => {
      expect(screen.getByText(/you.re booked/i)).toBeInTheDocument()
    })

    const postCall = fetchMock.mock.calls.find(
      ([, init]) => (init as RequestInit | undefined)?.method === "POST",
    )
    const headers = (postCall?.[1] as RequestInit)?.headers as Record<string, string>
    expect(headers["X-Captcha-Token"]).toBeUndefined()
  })

  it("mounts the widget, disables submit until the token callback fires, and sends the token header", async () => {
    const { fetchMock } = mockFetch({ captchaSiteKey: "site-key-abc" })
    vi.stubGlobal("fetch", fetchMock)

    let renderCallback: ((token: string) => void) | null = null
    const resetMock = vi.fn()
    window.turnstile = {
      render: vi.fn((_container: HTMLElement, options: { callback: (token: string) => void }) => {
        renderCallback = options.callback
        return "widget-1"
      }),
      reset: resetMock,
    }

    renderPage()
    await fillAndSelectSlot()

    await waitFor(() => expect(window.turnstile!.render).toHaveBeenCalled())

    const submitButton = screen.getByRole("button", { name: /confirm booking/i })
    expect(submitButton).toBeDisabled()

    expect(renderCallback).not.toBeNull()
    renderCallback!("captcha-token-xyz")

    await waitFor(() => expect(submitButton).not.toBeDisabled())

    await userEvent.click(submitButton)

    await waitFor(() => {
      expect(screen.getByText(/you.re booked/i)).toBeInTheDocument()
    })

    const postCall = fetchMock.mock.calls.find(
      ([, init]) => (init as RequestInit | undefined)?.method === "POST",
    )
    const headers = (postCall?.[1] as RequestInit)?.headers as Record<string, string>
    expect(headers["X-Captcha-Token"]).toBe("captcha-token-xyz")
  })

  it("resets the widget and shows the verification message on a 403 captcha failure", async () => {
    const { fetchMock } = mockFetch({
      captchaSiteKey: "site-key-abc",
      postStatus: 403,
      postBody: { error: { code: "FORBIDDEN", message: CAPTCHA_FAILED_MESSAGE, details: {} } },
    })
    vi.stubGlobal("fetch", fetchMock)

    let renderCallback: ((token: string) => void) | null = null
    const resetMock = vi.fn()
    window.turnstile = {
      render: vi.fn((_container: HTMLElement, options: { callback: (token: string) => void }) => {
        renderCallback = options.callback
        return "widget-1"
      }),
      reset: resetMock,
    }

    renderPage()
    await fillAndSelectSlot()
    await waitFor(() => expect(window.turnstile!.render).toHaveBeenCalled())
    renderCallback!("captcha-token-xyz")

    const submitButton = screen.getByRole("button", { name: /confirm booking/i })
    await waitFor(() => expect(submitButton).not.toBeDisabled())
    await userEvent.click(submitButton)

    await waitFor(() => {
      expect(screen.getByText(CAPTCHA_FAILED_MESSAGE)).toBeInTheDocument()
    })
    expect(screen.queryByText(NOT_ACCEPTING_MESSAGE)).not.toBeInTheDocument()
    expect(resetMock).toHaveBeenCalledWith("widget-1")
  })
})

describe("PublicBookingPage — single-slot link", () => {
  const SLOT = { start: "2026-09-02T09:30:00Z", end: "2026-09-02T10:00:00Z" }

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  function mockSingleSlot(opts: { taken?: boolean; postStatus?: number; postBody?: unknown }) {
    const calls: string[] = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString()
      calls.push(url)
      if (url.includes("/bookings") && init?.method === "POST") {
        return jsonResponse(opts.postBody ?? {}, opts.postStatus ?? 201)
      }
      return jsonResponse({
        ...CARD,
        captcha_site_key: null,
        slot: { ...SLOT, taken: opts.taken ?? false },
      })
    })
    return { fetchMock, calls }
  }

  async function fillDetails() {
    await userEvent.type(await screen.findByLabelText(/first name/i), "Jane")
    await userEvent.type(screen.getByLabelText(/last name/i), "Roe")
    await userEvent.type(screen.getByLabelText(/email/i), "jane@example.com")
  }

  it("shows its one time with no day picker and never asks for slots", async () => {
    const { fetchMock, calls } = mockSingleSlot({})
    vi.stubGlobal("fetch", fetchMock)

    renderPage()

    expect(await screen.findByTestId("single-slot-time")).toHaveTextContent("9:30 AM")
    expect(screen.queryByText("Pick a day")).not.toBeInTheDocument()
    expect(calls.some((url) => url.includes("/slots"))).toBe(false)
  })

  it("tells a later visitor the time has been taken", async () => {
    const { fetchMock } = mockSingleSlot({ taken: true })
    vi.stubGlobal("fetch", fetchMock)

    renderPage()

    expect(
      await screen.findByRole("heading", { name: "This time has been taken" }),
    ).toBeInTheDocument()
    expect(screen.queryByLabelText(/first name/i)).not.toBeInTheDocument()
  })

  it("says the time is taken when it goes while the form is open", async () => {
    const { fetchMock } = mockSingleSlot({ postStatus: 409 })
    vi.stubGlobal("fetch", fetchMock)

    renderPage()
    await fillDetails()
    await userEvent.click(screen.getByRole("button", { name: /confirm booking/i }))

    expect(
      await screen.findByRole("heading", { name: "This time has been taken" }),
    ).toBeInTheDocument()
  })

  it("shows a held request when the practice reviews self-bookings", async () => {
    const { fetchMock } = mockSingleSlot({
      postBody: {
        host_name: CARD.host_name,
        title: CARD.title,
        start_at: SLOT.start,
        end_at: SLOT.end,
        duration_minutes: CARD.duration_minutes,
        status: "requested",
      },
    })
    vi.stubGlobal("fetch", fetchMock)

    renderPage()
    await fillDetails()
    await userEvent.click(screen.getByRole("button", { name: /confirm booking/i }))

    expect(await screen.findByRole("heading", { name: "Request sent" })).toBeInTheDocument()
    expect(screen.getByText(/held for you while Test Therapist reviews/)).toBeInTheDocument()
  })
})

describe("PublicBookingPage — booking window", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  function localDate(daysFromToday: number): string {
    const d = new Date()
    d.setDate(d.getDate() + daysFromToday)
    const mm = String(d.getMonth() + 1).padStart(2, "0")
    const dd = String(d.getDate()).padStart(2, "0")
    return `${d.getFullYear()}-${mm}-${dd}`
  }

  it("offers days only through the link's last bookable date", async () => {
    vi.stubGlobal("fetch", mockFetch({ bookableThrough: localDate(3) }).fetchMock)

    renderPage()

    await waitFor(() => expect(screen.getAllByTestId("booking-day")).toHaveLength(3))
  })

  it("offers the full fortnight when the card names no last date", async () => {
    vi.stubGlobal("fetch", mockFetch({}).fetchMock)

    renderPage()

    expect(await screen.findAllByTestId("booking-day")).toHaveLength(14)
  })
})
