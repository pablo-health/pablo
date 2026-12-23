// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, screen } from "@testing-library/react"
import { renderWithProviders } from "@/test/renderWithProviders"
import { ApiError } from "@/lib/api/client"
import { PracticeExportPage } from "../PracticeExportPage"

const download = vi.fn()

vi.mock("../../DriveCopyCard", () => ({ DriveCopyCard: () => null }))
vi.mock("@/lib/api/practiceExport", () => ({
  downloadPracticeExport: (...args: unknown[]) => download(...args),
}))

describe("PracticeExportPage", () => {
  beforeEach(() => {
    download.mockReset()
  })

  it("someone who does not run the practice is told who can export it", async () => {
    download.mockRejectedValue(new ApiError("NOT_PRACTICE_ADMIN", "no", undefined, 403))
    renderWithProviders(<PracticeExportPage />)
    fireEvent.click(screen.getByRole("button", { name: "Export practice data" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Only the practice owner or a practice admin can export the practice.",
    )
  })

  it("a platform admin without the security key is told to use it", async () => {
    download.mockRejectedValue(new ApiError("HARDWARE_KEY_REQUIRED", "no", undefined, 403))
    renderWithProviders(<PracticeExportPage />)
    fireEvent.click(screen.getByRole("button", { name: "Export practice data" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Sign in with your security key to export the practice.",
    )
  })

  it("any other failure asks for another try", async () => {
    download.mockRejectedValue(new ApiError("SERVER_ERROR", "no", undefined, 500))
    renderWithProviders(<PracticeExportPage />)
    fireEvent.click(screen.getByRole("button", { name: "Export practice data" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The export didn't download. Try again.",
    )
  })
})
