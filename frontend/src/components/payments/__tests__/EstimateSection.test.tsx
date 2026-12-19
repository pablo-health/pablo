// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The Estimate part of the Billing tab, over a fake of the estimate routes
 * that keeps the client's estimates as the server would: issuing moves a
 * draft to issued (to the portal when the practice offers it) and replaces
 * the estimate it supersedes.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { EstimateSection } from "../EstimateSection"
import { ApiError } from "@/lib/api/client"
import * as estimatesApi from "@/lib/api/goodFaithEstimates"
import type { GoodFaithEstimate } from "@/types/goodFaithEstimates"

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ user: null, loading: false, getIdToken: async () => null }),
}))
vi.mock("@/lib/api/goodFaithEstimates")
const portal = vi.hoisted(() => ({ enabled: true }))
vi.mock("@/lib/api/portalSettings", () => ({
  getPortalSettings: async () => ({ enabled: portal.enabled, decided: true, modules: {} }),
}))
const deployment = vi.hoisted(() => ({ portal: true }))
vi.mock("@/lib/featureGates", () => ({
  useFeature: (name: string) => name === "patient_portal" && deployment.portal,
}))
const saveFile = vi.hoisted(() => vi.fn())
vi.mock("@/lib/saveFile", () => ({ saveFile }))

const PDF = { blob: new Blob(["%PDF"]), filename: "good-faith-estimate-2026-12-01.pdf" }

function estimate(fields: Partial<GoodFaithEstimate>): GoodFaithEstimate {
  return {
    id: "e1",
    patient_id: "p1",
    status: "issued",
    trigger: "scheduled",
    delivered_via: "portal",
    due_by: null,
    overdue: false,
    period_start: "2026-12-01",
    period_end: "2027-11-30",
    line_items: [
      { description: "Psychotherapy, 53 minutes", service_code: "90837", unit_cents: 15000, quantity: 52 },
    ],
    diagnosis_codes: [],
    total_cents: 780000,
    issued_at: "2026-12-03T15:00:00Z",
    supersedes_id: null,
    created_at: "2026-12-01T15:00:00Z",
    reissue_reason: null,
    acknowledged_at: null,
    billed_cents: 30000,
    over_by_300: false,
    ...fields,
  }
}

let store: GoodFaithEstimate[] = []

beforeEach(() => {
  vi.clearAllMocks()
  portal.enabled = true
  deployment.portal = true
  store = []
  vi.mocked(estimatesApi.listEstimates).mockImplementation(async () => ({ data: [...store] }))
  vi.mocked(estimatesApi.getEstimate).mockImplementation(
    async (_p, id) => store.find((e) => e.id === id)!,
  )
  vi.mocked(estimatesApi.downloadEstimate).mockResolvedValue(PDF)
  vi.mocked(estimatesApi.updateEstimate).mockImplementation(async (_p, id, change) => {
    store = store.map((e) => (e.id === id ? { ...e, ...change } as GoodFaithEstimate : e))
    return store.find((e) => e.id === id)!
  })
  vi.mocked(estimatesApi.issueEstimate).mockImplementation(async (_p, id) => {
    const draft = store.find((e) => e.id === id)!
    store = store.map((e) => {
      if (e.id === id) {
        return {
          ...e,
          status: "issued",
          delivered_via: portal.enabled ? "portal" : "clinician",
          issued_at: "2026-12-10T15:00:00Z",
          due_by: null,
          reissue_reason: null,
        }
      }
      return e.status === "issued" && draft.supersedes_id === e.id ? { ...e, status: "superseded" } : e
    })
    return PDF
  })
  vi.mocked(estimatesApi.voidEstimate).mockImplementation(async (_p, id) => {
    store = store.map((e) => (e.id === id ? { ...e, status: "void" } : e))
    return store.find((e) => e.id === id)!
  })
  vi.mocked(estimatesApi.createEstimate).mockImplementation(async () => {
    const draft = estimate({
      id: "new",
      status: "draft",
      trigger: "scheduled",
      delivered_via: null,
      issued_at: null,
      billed_cents: null,
    })
    store = [...store, draft]
    return draft
  })
})

function renderSection({ selfPay = true } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <EstimateSection patientId="p1" selfPay={selfPay} />
    </QueryClientProvider>,
  )
}

const REISSUE = estimate({
  id: "e2",
  status: "draft",
  trigger: "reissue",
  reissue_reason: "frequency_changed",
  due_by: "2026-12-04",
  delivered_via: null,
  issued_at: null,
  supersedes_id: "e1",
  billed_cents: null,
  line_items: [
    { description: "Psychotherapy, 53 minutes", service_code: "90837", unit_cents: 15000, quantity: 104 },
  ],
  total_cents: 1560000,
})

describe("EstimateSection", () => {
  it("shows the current estimate: services, rate, period, total, how it was delivered and its PDF", async () => {
    store = [estimate({ acknowledged_at: "2026-12-04T12:00:00Z" })]
    renderSection()

    const current = await screen.findByTestId("estimate-current")
    expect(current).toHaveTextContent("Psychotherapy, 53 minutes (90837)")
    expect(current).toHaveTextContent("52 × $150.00")
    expect(current).toHaveTextContent("Dec 1, 2026 – Nov 30, 2027")
    expect(current).toHaveTextContent("$7,800.00")
    expect(within(current).getByTestId("estimate-delivery")).toHaveTextContent(
      "Sent to portal, Dec 3 · received Dec 4",
    )

    await userEvent.click(within(current).getByRole("button", { name: "View PDF" }))
    await waitFor(() => expect(saveFile).toHaveBeenCalledWith(PDF.blob, PDF.filename))
    expect(estimatesApi.downloadEstimate).toHaveBeenCalledWith("p1", "e1")
  })

  it("shows billed so far against the total, with a bar", async () => {
    store = [estimate({ billed_cents: 30000 })]
    renderSection()

    const billed = await screen.findByTestId("estimate-billed")
    expect(billed).toHaveTextContent("Billed so far: $300.00 of $7,800.00")
    const bar = within(billed).getByRole("progressbar", { name: "Billed so far" })
    expect(bar).toHaveAttribute("aria-valuenow", "4")
    expect(bar).not.toHaveAttribute("data-warning")
  })

  it("takes the warning style when billing is $300 past the estimate, and only then", async () => {
    store = [estimate({ billed_cents: 810000, over_by_300: true })]
    const { unmount } = renderSection()
    const over = await screen.findByRole("progressbar", { name: "Billed so far" })
    expect(over).toHaveAttribute("data-warning", "true")
    expect(over).toHaveAttribute("aria-valuenow", "100")
    unmount()

    store = [estimate({ billed_cents: 809900, over_by_300: false })]
    renderSection()
    expect(await screen.findByRole("progressbar", { name: "Billed so far" })).not.toHaveAttribute(
      "data-warning",
    )
  })

  it("with a pending re-issue, says why and by when on one line, with one button", async () => {
    store = [estimate({}), REISSUE]
    renderSection()

    const due = await screen.findByTestId("estimate-due")
    expect(due).toHaveTextContent("How often sessions happen changed. New estimate due Dec 4.")
    expect(screen.getAllByTestId("estimate-due")).toHaveLength(1)
    expect(screen.getAllByRole("button", { name: "Draft new estimate" })).toHaveLength(1)
    expect(screen.queryByRole("button", { name: "Draft estimate" })).not.toBeInTheDocument()
  })

  it("has no draft button while nothing is pending", async () => {
    store = [estimate({})]
    renderSection()
    await screen.findByTestId("estimate-current")
    expect(screen.queryByTestId("estimate-due")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Draft/ })).not.toBeInTheDocument()
  })

  it("says the client asked, and flags a late one", async () => {
    store = [
      estimate({}),
      { ...REISSUE, reissue_reason: "client_request", overdue: true, due_by: "2026-12-02" },
    ]
    renderSection()
    expect(await screen.findByTestId("estimate-due")).toHaveTextContent(
      "The client asked for a new estimate. New estimate was due Dec 2.",
    )
  })

  it("opens the editor on the re-issue draft, pre-filled from the schedule and fee", async () => {
    store = [estimate({}), REISSUE]
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    expect(within(dialog).getByLabelText("Service")).toHaveValue("Psychotherapy, 53 minutes")
    expect(within(dialog).getByLabelText("Code")).toHaveValue("90837")
    expect(within(dialog).getByLabelText("Fee")).toHaveValue("150.00")
    expect(within(dialog).getByLabelText("Count")).toHaveValue("104")
    expect(within(dialog).getByTestId("estimate-editor-total")).toHaveTextContent("$15,600.00")
    expect(estimatesApi.createEstimate).not.toHaveBeenCalled()
  })

  it("Issue with the portal on sends it there, and the old one moves to Earlier estimates", async () => {
    store = [estimate({}), REISSUE]
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    expect(dialog).toHaveTextContent("Issue sends it to the client’s portal.")
    await userEvent.click(within(dialog).getByRole("button", { name: "Issue" }))

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())
    await waitFor(() =>
      expect(screen.getByTestId("estimate-delivery")).toHaveTextContent("Sent to portal, Dec 10"),
    )
    expect(estimatesApi.updateEstimate).not.toHaveBeenCalled()
    expect(saveFile).not.toHaveBeenCalled()
    expect(screen.queryByTestId("estimate-due")).not.toBeInTheDocument()
    expect(screen.getByTestId("estimate-earlier")).toHaveTextContent("Earlier estimates (1)")
    expect(screen.getByTestId("estimate-earlier")).toHaveTextContent("Replaced")
  })

  it("Issue with the portal off downloads the PDF to hand over", async () => {
    portal.enabled = false
    store = [estimate({}), REISSUE]
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    await waitFor(() => expect(dialog).toHaveTextContent("Issue downloads a PDF to give the client."))
    await userEvent.click(within(dialog).getByRole("button", { name: "Issue" }))

    await waitFor(() =>
      expect(screen.getByTestId("estimate-delivery")).toHaveTextContent("Given as PDF, Dec 10"),
    )
    expect(saveFile).toHaveBeenCalledWith(PDF.blob, PDF.filename)
  })

  it("hints at a PDF when the deployment serves no portal, whatever the practice chose", async () => {
    deployment.portal = false
    store = [estimate({}), REISSUE]
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    expect(await screen.findByRole("dialog")).toHaveTextContent(
      "Issue downloads a PDF to give the client.",
    )
  })

  it("saves an edit before issuing", async () => {
    store = [estimate({}), REISSUE]
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    const fee = within(dialog).getByLabelText("Fee")
    await userEvent.clear(fee)
    await userEvent.type(fee, "160")
    expect(within(dialog).getByTestId("estimate-editor-total")).toHaveTextContent("$16,640.00")
    await userEvent.click(within(dialog).getByRole("button", { name: "Issue" }))

    await waitFor(() => expect(estimatesApi.issueEstimate).toHaveBeenCalled())
    expect(estimatesApi.updateEstimate).toHaveBeenCalledWith(
      "p1",
      "e2",
      expect.objectContaining({
        line_items: [
          { description: "Psychotherapy, 53 minutes", service_code: "90837", unit_cents: 16000, quantity: 104 },
        ],
      }),
    )
    const order = (fn: unknown) => vi.mocked(fn as () => void).mock.invocationCallOrder[0]
    expect(order(estimatesApi.updateEstimate)).toBeLessThan(order(estimatesApi.issueEstimate))
  })

  it("says which practice details to add when Issue is refused for them", async () => {
    vi.mocked(estimatesApi.issueEstimate).mockRejectedValue(
      new ApiError(
        "UNKNOWN_ERROR",
        "The estimate is missing required information.",
        {
          message: "The estimate is missing required information.",
          missing: ["provider.npi", "provider.tax_id"],
        },
        422,
      ),
    )
    store = [estimate({}), REISSUE]
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    await userEvent.click(within(dialog).getByRole("button", { name: "Issue" }))

    const alert = await within(dialog).findByRole("alert")
    expect(alert).toHaveTextContent("Add the practice’s NPI and tax ID in billing settings, then issue.")
    expect(within(alert).getByRole("link", { name: "Open billing settings" })).toHaveAttribute(
      "href",
      "/dashboard/billing/setup/identity",
    )
  })

  it("shows the server's words for any other refusal", async () => {
    vi.mocked(estimatesApi.issueEstimate).mockRejectedValue(
      new ApiError(
        "UNKNOWN_ERROR",
        "This client has no clinician to name on the estimate.",
        { message: "This client has no clinician to name on the estimate.", missing: ["provider.clinician"] },
        422,
      ),
    )
    store = [estimate({}), REISSUE]
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    await userEvent.click(within(dialog).getByRole("button", { name: "Issue" }))

    const alert = await within(dialog).findByRole("alert")
    expect(alert).toHaveTextContent("This client has no clinician to name on the estimate.")
    expect(within(alert).queryByRole("link")).not.toBeInTheDocument()
  })

  it("closes once issued even when reading it back fails, and keeps the PDF", async () => {
    store = [estimate({}), REISSUE]
    renderSection()
    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    vi.mocked(estimatesApi.getEstimate).mockRejectedValue(new Error("network"))
    await userEvent.click(within(dialog).getByRole("button", { name: "Issue" }))

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())
    expect(saveFile).toHaveBeenCalledWith(PDF.blob, PDF.filename)
    await waitFor(() =>
      expect(screen.getByTestId("estimate-delivery")).toHaveTextContent("Sent to portal, Dec 10"),
    )
    expect(estimatesApi.issueEstimate).toHaveBeenCalledTimes(1)
  })

  it("offers the re-issue over a scheduled draft due sooner", async () => {
    const sooner = {
      ...REISSUE,
      id: "e9",
      trigger: "scheduled",
      reissue_reason: null,
      due_by: "2026-12-02",
      supersedes_id: null,
      line_items: [{ ...REISSUE.line_items[0], quantity: 52 }],
    }
    store = [estimate({}), sooner, REISSUE]
    renderSection()

    expect(await screen.findByTestId("estimate-due")).toHaveTextContent(
      "How often sessions happen changed. New estimate due Dec 4.",
    )
    await userEvent.click(screen.getByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    expect(within(dialog).getByLabelText("Count")).toHaveValue("104")
  })

  it("keeps Void in the More menu, not beside Issue", async () => {
    store = [estimate({}), REISSUE]
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft new estimate" }))
    const dialog = await screen.findByRole("dialog")
    expect(within(dialog).queryByRole("button", { name: "Void this draft" })).not.toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole("button", { name: "More" }))
    await userEvent.click(within(dialog).getByRole("button", { name: "Void this draft" }))

    await waitFor(() => expect(estimatesApi.voidEstimate).toHaveBeenCalledWith("p1", "e2"))
    await waitFor(() => expect(screen.queryByTestId("estimate-due")).not.toBeInTheDocument())
  })

  it("lists earlier estimates collapsed, each with a download", async () => {
    store = [
      estimate({ id: "e3", issued_at: "2026-12-09T15:00:00Z" }),
      estimate({ id: "e1", status: "superseded", delivered_via: "clinician" }),
      estimate({ id: "e0", status: "void", issued_at: null, delivered_via: null }),
      { ...REISSUE, supersedes_id: "e3" },
    ]
    renderSection()

    const earlier = await screen.findByTestId("estimate-earlier")
    expect(earlier).not.toHaveAttribute("open")
    expect(earlier).toHaveTextContent("Earlier estimates (2)")
    expect(earlier).toHaveTextContent("Replaced, Given as PDF, Dec 3")
    expect(earlier).toHaveTextContent("Void")
    expect(within(earlier).getAllByRole("button", { name: "Download", hidden: true })).toHaveLength(1)
  })

  it("offers Draft estimate to a self-pay client with none, and opens the new draft", async () => {
    renderSection({ selfPay: true })

    const empty = await screen.findByTestId("estimate-empty")
    expect(empty).toHaveTextContent("No estimate yet for this client.")
    await userEvent.click(within(empty).getByRole("button", { name: "Draft estimate" }))

    expect(await screen.findByRole("dialog")).toBeInTheDocument()
    expect(estimatesApi.createEstimate).toHaveBeenCalledWith("p1")
  })

  it("shows the server's reason when there is nothing to draft from", async () => {
    vi.mocked(estimatesApi.createEstimate).mockRejectedValue(
      new Error("Add the services and the dates they cover; this client has nothing booked."),
    )
    renderSection()

    await userEvent.click(await screen.findByRole("button", { name: "Draft estimate" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("this client has nothing booked")
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  })

  it("opens a fallback draft in the same editor, with its due line", async () => {
    store = [
      estimate({
        id: "f1",
        status: "draft",
        trigger: "scheduled",
        due_by: "2026-12-05",
        delivered_via: null,
        issued_at: null,
        billed_cents: null,
        line_items: [{ description: "Session", service_code: null, unit_cents: null, quantity: 1 }],
        total_cents: null,
      }),
    ]
    renderSection()

    expect(await screen.findByTestId("estimate-due")).toHaveTextContent("Estimate due Dec 5.")
    await userEvent.click(screen.getByRole("button", { name: "Draft estimate" }))
    const dialog = await screen.findByRole("dialog")
    expect(within(dialog).getByTestId("estimate-editor-total")).toHaveTextContent(
      "add a fee to each service",
    )
    expect(within(dialog).getByRole("button", { name: "Issue" })).toBeDisabled()
    expect(estimatesApi.createEstimate).not.toHaveBeenCalled()
  })
})
