// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The client's estimates in the portal, over a fake of the patient routes:
 * the list (issued only, as the server sends), a download, the receipt and
 * the request for a new one.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { ReactNode } from "react"
import { EstimatesGate, EstimatesSummary, PortalEstimates, estimatesKey } from "../PortalEstimates"
import * as api from "@/lib/api/patientEstimates"
import type { GoodFaithEstimate } from "@/types/goodFaithEstimates"

vi.mock("@/lib/api/patientEstimates")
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
    line_items: [{ description: "Session", service_code: "90837", unit_cents: 15000, quantity: 52 }],
    diagnosis_codes: [],
    total_cents: 780000,
    issued_at: "2026-12-03T15:00:00Z",
    supersedes_id: null,
    created_at: "2026-12-01T15:00:00Z",
    reissue_reason: null,
    acknowledged_at: null,
    billed_cents: null,
    over_by_300: false,
    ...fields,
  }
}

let store: GoodFaithEstimate[] = []

beforeEach(() => {
  vi.clearAllMocks()
  store = [estimate({})]
  vi.mocked(api.listMyEstimates).mockImplementation(async () => ({ data: [...store] }))
  vi.mocked(api.downloadMyEstimate).mockResolvedValue(PDF)
  vi.mocked(api.acknowledgeMyEstimate).mockImplementation(async (_t, id) => {
    store = store.map((e) =>
      e.id === id ? { ...e, acknowledged_at: e.acknowledged_at ?? "2026-12-04T12:00:00Z" } : e,
    )
    return store.find((e) => e.id === id)!
  })
  vi.mocked(api.requestNewEstimate).mockResolvedValue()
})

let client: QueryClient

function renderWith(ui: ReactNode) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

describe("PortalEstimates", () => {
  it("lists each issued estimate with its period, total and a download", async () => {
    renderWith(<PortalEstimates sessionToken="tok" />)

    const row = await screen.findByTestId("portal-estimate")
    expect(row).toHaveTextContent("Dec 1, 2026 – Nov 30, 2027")
    expect(row).toHaveTextContent("$7,800.00")
    expect(row).toHaveTextContent("Issued Dec 3")
    await userEvent.click(within(row).getByRole("button", { name: "Download" }))
    await waitFor(() => expect(saveFile).toHaveBeenCalledWith(PDF.blob, PDF.filename))
    expect(api.downloadMyEstimate).toHaveBeenCalledWith("tok", "e1")
  })

  it("acknowledges one sent to the portal, and then shows it received", async () => {
    renderWith(<PortalEstimates sessionToken="tok" />)

    await userEvent.click(await screen.findByRole("button", { name: "I received this estimate" }))
    await waitFor(() => expect(screen.getByTestId("portal-estimate")).toHaveTextContent("received Dec 4"))
    expect(api.acknowledgeMyEstimate).toHaveBeenCalledWith("tok", "e1")
    expect(screen.queryByRole("button", { name: "I received this estimate" })).not.toBeInTheDocument()
  })

  it("asks for no receipt on one signed in intake or handed over", async () => {
    store = [
      estimate({ id: "a", delivered_via: "packet_signature" }),
      estimate({ id: "b", delivered_via: "clinician", issued_at: "2026-11-01T15:00:00Z" }),
    ]
    renderWith(<PortalEstimates sessionToken="tok" />)

    expect(await screen.findAllByTestId("portal-estimate")).toHaveLength(2)
    expect(screen.queryByRole("button", { name: "I received this estimate" })).not.toBeInTheDocument()
  })

  it("requests a new estimate once, then reads as requested", async () => {
    renderWith(<PortalEstimates sessionToken="tok" />)

    await userEvent.click(await screen.findByRole("button", { name: "Request a new estimate" }))
    expect(await screen.findByTestId("portal-estimates-requested")).toHaveTextContent(
      "New estimate requested.",
    )
    expect(screen.queryByRole("button", { name: "Request a new estimate" })).not.toBeInTheDocument()
    expect(api.requestNewEstimate).toHaveBeenCalledTimes(1)
  })
})

describe("EstimatesGate", () => {
  it("shows the section once the client has an estimate", async () => {
    renderWith(
      <EstimatesGate sessionToken="tok">
        <p>section</p>
      </EstimatesGate>,
    )
    expect(await screen.findByText("section")).toBeInTheDocument()
  })

  it("hides it while the client has none", async () => {
    store = []
    renderWith(
      <EstimatesGate sessionToken="tok">
        <p>section</p>
      </EstimatesGate>,
    )
    await waitFor(() =>
      expect(client.getQueryState(estimatesKey("tok"))?.status).toBe("success"),
    )
    expect(screen.queryByText("section")).not.toBeInTheDocument()
  })
})

describe("EstimatesSummary", () => {
  it("points at one waiting for a receipt", async () => {
    renderWith(<EstimatesSummary sessionToken="tok" />)
    expect(await screen.findByText("A new estimate to look at")).toBeInTheDocument()
  })

  it("is quiet once everything is received", async () => {
    store = [estimate({ acknowledged_at: "2026-12-04T12:00:00Z" })]
    renderWith(<EstimatesSummary sessionToken="tok" />)
    expect(await screen.findByText("Your estimates")).toBeInTheDocument()
  })
})
