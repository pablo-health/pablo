// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Billing > Refresh eligibility. What these would catch: a partial report
 * while a pass is still open; a group out of order or a row under the wrong
 * heading; an action sentence that drifts from the spec or says "covered";
 * a carve-out row claiming benefits nobody found; a row not naming the pass
 * that answered it; any way to take the report off the page.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import type { RefreshReport, RefreshReportRow, RefreshRun } from "@/lib/api/eligibilityRefresh"
import { RefreshEligibilityPage } from "../RefreshEligibilityPage"

const latest = vi.hoisted(() => ({ current: undefined as RefreshRun | null | undefined }))
const report = vi.hoisted(() => ({ current: undefined as RefreshReport | undefined }))
const admin = vi.hoisted(() => ({ current: true }))
const mutate = vi.hoisted(() => vi.fn())

vi.mock("../../eligibilityRefresh/useEligibilityRefresh", () => ({
  refreshKeys: { latest: ["eligibilityRefresh", "latest"] },
  useLatestRefreshRun: () => ({ data: latest.current }),
  useRefreshReport: () => ({ data: report.current }),
  useStartRefreshRun: () => ({ mutate, isPending: false, error: null }),
}))
vi.mock("../../useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({ data: { is_practice_admin: admin.current }, isError: false }),
}))
vi.mock("@tanstack/react-query", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-query")>()),
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}))

const AT = "2027-01-04T14:00:00Z"

function run(status: string): RefreshRun {
  return {
    id: "run-1",
    status,
    total: 6,
    check_count: 8,
    started_at: AT,
    finished_at: status === "running" ? null : AT,
    passes: [
      {
        pass_kind: "primary",
        service_type: "MH",
        ordinal: 1,
        status: "complete",
        check_count: 6,
        completed: 6,
        failed: 0,
        pending: 0,
        started_at: AT,
        finished_at: AT,
      },
      {
        pass_kind: "carveout",
        service_type: "MH",
        ordinal: 2,
        status: "submitted",
        check_count: 2,
        completed: 1,
        failed: 0,
        pending: 1,
        started_at: AT,
        finished_at: null,
      },
    ],
  }
}

function row(id: string, fields: Partial<RefreshReportRow>): RefreshReportRow {
  return {
    patient_id: id,
    first_name: "Client",
    last_name: id,
    group: "active",
    also: [],
    answered_by: "primary",
    answered_service_type: "MH",
    checked_at: AT,
    plan_name: "Gold Plan HMO",
    plan_on_file: null,
    copay_cents: null,
    coinsurance_pct: null,
    deductible_remaining_cents: null,
    carveout_name: null,
    error_code: null,
    error_detail: null,
    ...fields,
  }
}

const ROWS = [
  row("Ended", { group: "coverage_ended", plan_name: null }),
  row("Changed", { group: "plan_changed", plan_on_file: "Silver Plan PPO" }),
  row("Failed", { group: "check_failed", error_code: "72" }),
  row("Carved", {
    group: "carveout",
    carveout_name: "Example Behavioral Health",
    answered_by: "carveout",
    copay_cents: 3000,
    also: ["authorization"],
  }),
  row("Phone", { group: "carveout", carveout_name: "Example Behavioral Health" }),
  row("Auth", { group: "authorization" }),
  row("Copay", {
    group: "active",
    copay_cents: 2500,
    deductible_remaining_cents: 12000,
    answered_by: "service_type",
    answered_service_type: "A6",
  }),
]

const REPORT: RefreshReport = {
  run_id: "run-1",
  started_at: AT,
  finished_at: AT,
  clients_checked: 7,
  check_count: 8,
  needs_action: 6,
  rows: ROWS,
  payers: [
    {
      payer_id: "87726",
      name: "United",
      profile: {
        payer_id: "87726",
        answered: 44,
        service_types: { A6: { checks: 44, answered: 41 } },
        carveouts: [],
        pass_checks: { primary: 44 },
        reject_codes: {},
        follow_ups: {},
        response_seconds: [240],
        median_response_seconds: 240,
      },
    },
    { payer_id: "11111", name: "Nothing Known", profile: null },
  ],
}

function rowText(name: string): string {
  const link = screen.getByRole("link", { name: `Client ${name}` })
  return link.closest("li")!.textContent ?? ""
}

beforeEach(() => {
  vi.clearAllMocks()
  admin.current = true
  latest.current = run("complete")
  report.current = REPORT
})

describe("RefreshEligibilityPage", () => {
  it("shows each pass's progress and no report while a pass is open", () => {
    latest.current = run("running")
    render(<RefreshEligibilityPage />)
    const progress = screen.getByTestId("refresh-progress")
    expect(within(progress).getByText("First check: 6 of 6 answered")).toBeInTheDocument()
    expect(within(progress).getByText("Mental-health administrators: 1 of 2 answered")).toBeInTheDocument()
    expect(screen.queryByTestId("refresh-report")).toBeNull()
    expect(screen.getByRole("button", { name: "Refresh eligibility" })).toBeDisabled()
  })

  it("lists the groups in order, each row with its next step", () => {
    render(<RefreshEligibilityPage />)
    const headings = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)
    expect(headings).toEqual([
      "Coverage inactive or ended (1)",
      "Plan changed (1)",
      "Check did not go through (1)",
      "Mental health handled by another payer (2)",
      "Authorization needed (1)",
      "Plan active (1)",
    ])
    expect(screen.getByText(/7 clients checked, 8 checks sent\. 6 to contact\./)).toBeInTheDocument()
    expect(rowText("Ended")).toContain("Ask for the new card.")
    expect(rowText("Changed")).toContain("Update the plan on file to Gold Plan HMO.")
    expect(rowText("Failed")).toContain("Member ID not found: check the card.")
    expect(rowText("Carved")).toContain(
      "Mental health is handled by Example Behavioral Health. Collect copay of $30.00.",
    )
    expect(rowText("Phone")).toContain(
      "Mental health is handled by Example Behavioral Health. Check by phone.",
    )
    expect(rowText("Auth")).toContain("Get an authorization before the next session.")
    const active = rowText("Copay")
    expect(active).toContain(`Plan active as of ${new Date(AT).toLocaleDateString()}.`)
    expect(active).toContain("Collect copay of $25.00. Deductible $120.00 left.")
    expect(screen.getByTestId("refresh-report").textContent).not.toMatch(/covered/i)
  })

  it("names the pass that answered each row and the other groups that apply", () => {
    render(<RefreshEligibilityPage />)
    expect(rowText("Carved")).toContain("Answered by the mental-health administrator")
    expect(rowText("Carved")).toContain("Also: authorization needed.")
    expect(rowText("Copay")).toContain("Answered on a second service type")
    expect(rowText("Ended")).toContain("Answered on the first check")
  })

  it("links each row to the client's chart", () => {
    render(<RefreshEligibilityPage />)
    expect(screen.getByRole("link", { name: "Client Failed" })).toHaveAttribute(
      "href",
      "/dashboard/patients/Failed",
    )
  })

  it("shows what is known about each payer in the run, with its counts", () => {
    render(<RefreshEligibilityPage />)
    const [panel] = screen.getAllByTestId("payer-profile")
    expect(screen.getAllByTestId("payer-profile")).toHaveLength(1)
    expect(panel.textContent).toContain("What we know about this payer: United")
    expect(panel.textContent).toContain("Answered with service type A6 in 41 of 44 checks.")
  })

  it("offers no way to take the report off the page", () => {
    render(<RefreshEligibilityPage />)
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Refresh eligibility"])
  })

  it("starts a run from the button", () => {
    latest.current = null
    report.current = undefined
    render(<RefreshEligibilityPage />)
    screen.getByRole("button", { name: "Refresh eligibility" }).click()
    expect(mutate).toHaveBeenCalledTimes(1)
  })

  it("shows a clinician who is not an admin the admin-only line and no button", () => {
    admin.current = false
    render(<RefreshEligibilityPage />)
    expect(screen.getByTestId("practice-admin-only")).toBeInTheDocument()
    expect(screen.queryByRole("button")).toBeNull()
  })
})
