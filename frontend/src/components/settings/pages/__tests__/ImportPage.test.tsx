// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { screen, fireEvent, waitFor } from "@testing-library/react"
import { renderWithProviders } from "@/test/renderWithProviders"
import { ImportPage } from "../ImportPage"

const startImport = vi.fn()

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }))
vi.mock("../../import/CoverageImportCard", () => ({ CoverageImportCard: () => null }))
vi.mock("../../import/useImport", () => ({
  importKeys: { run: (id: string) => ["import", id], runs: () => ["imports"] },
  useImportHistory: () => ({ data: { runs: [] } }),
  useImportRun: () => ({ data: undefined }),
}))
vi.mock("@/lib/api/migration", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/migration")>()),
  startImport: (...args: unknown[]) => startImport(...args),
}))

function upload() {
  const file = new File(["zip"], "practice-export.zip", { type: "application/zip" })
  fireEvent.change(screen.getByTestId("import-archive-input"), { target: { files: [file] } })
  return file
}

describe("ImportPage", () => {
  beforeEach(() => {
    startImport.mockReset().mockResolvedValue({ id: "run-1", state: "previewing" })
  })

  it("imports from SimplePractice with its password by default", async () => {
    renderWithProviders(<ImportPage />)
    expect(screen.getByRole("heading", { name: "Import from SimplePractice" })).toBeInTheDocument()
    fireEvent.change(screen.getByTestId("import-archive-password"), { target: { value: "s3cret" } })
    const file = upload()
    await waitFor(() => expect(startImport).toHaveBeenCalledWith(file, "both", "s3cret", "simplepractice"))
  })

  it("offers a Pablo export, which needs no password", async () => {
    renderWithProviders(<ImportPage />)
    fireEvent.change(screen.getByTestId("import-archive-password"), { target: { value: "left over" } })
    fireEvent.click(screen.getByLabelText("A Pablo export"))
    expect(screen.getByRole("heading", { name: "Import a Pablo export" })).toBeInTheDocument()
    expect(screen.queryByTestId("import-archive-password")).not.toBeInTheDocument()
    const file = upload()
    await waitFor(() => expect(startImport).toHaveBeenCalledWith(file, "both", undefined, "pablo_export"))
  })
})
