// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { screen, fireEvent, waitFor, within } from "@testing-library/react"
import { renderWithProviders } from "@/test/renderWithProviders"
import { CoverageImportCard } from "../CoverageImportCard"

const importCoverageCsv = vi.hoisted(() => vi.fn())
const downloadCoverageImportTemplate = vi.hoisted(() => vi.fn())
const saveFile = vi.hoisted(() => vi.fn())

vi.mock("@/lib/api/coverage", () => ({
  importCoverageCsv: (...args: unknown[]) => importCoverageCsv(...args),
  downloadCoverageImportTemplate: (...args: unknown[]) => downloadCoverageImportTemplate(...args),
}))
vi.mock("@/lib/saveFile", () => ({ saveFile: (...args: unknown[]) => saveFile(...args) }))

let isPracticeAdmin = true
vi.mock("../../useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({ data: { is_practice_admin: isPracticeAdmin }, isError: false }),
}))

function upload() {
  const file = new File(["First Name\r\n"], "plans.csv", { type: "text/csv" })
  fireEvent.change(screen.getByTestId("coverage-import-input"), { target: { files: [file] } })
  return file
}

describe("CoverageImportCard", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    isPracticeAdmin = true
  })

  it("uploads the file and lists each rejected row with what to fix", async () => {
    importCoverageCsv.mockResolvedValue({
      created: 2,
      updated: 1,
      unchanged: 4,
      rejected: 2,
      rows: [
        { row_number: 3, problem: "No client with this name and date of birth." },
        { row_number: 9, problem: "Member ID is blank." },
      ],
    })
    renderWithProviders(<CoverageImportCard />)

    const file = upload()

    const result = await screen.findByTestId("coverage-import-result")
    expect(importCoverageCsv).toHaveBeenCalledWith(file)
    expect(result).toHaveTextContent("Insurance added or updated for 3 clients.")
    expect(result).toHaveTextContent("4 already matched what's on file.")
    expect(result).toHaveTextContent("2 rows weren't imported.")
    const rows = within(screen.getByTestId("coverage-import-rejected")).getAllByRole("row")
    expect(rows.slice(1).map((row) => row.textContent)).toEqual([
      "3No client with this name and date of birth.",
      "9Member ID is blank.",
    ])
  })

  it("saves the template", async () => {
    const blob = new Blob(["First Name"])
    downloadCoverageImportTemplate.mockResolvedValue(blob)
    renderWithProviders(<CoverageImportCard />)

    fireEvent.click(screen.getByTestId("coverage-import-template"))

    await waitFor(() =>
      expect(saveFile).toHaveBeenCalledWith(blob, "insurance-on-file-template.csv"),
    )
  })

  it("is read-only for a clinician who is not a practice admin", () => {
    isPracticeAdmin = false
    renderWithProviders(<CoverageImportCard />)

    expect(screen.getByTestId("practice-admin-only")).toBeInTheDocument()
    expect(screen.getByTestId("coverage-import-input")).toBeDisabled()
    expect(screen.getByTestId("coverage-import-template")).toBeDisabled()
  })
})
