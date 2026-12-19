// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The weekly copy to the practice's Google Drive, from Settings > Export,
 * against the stand-in Google (scripts/e2e/fake_google_drive.py).
 *
 * An administrator ticks the agreement and connects; the browser goes to the
 * stand-in's authorization page and straight back, and the page finishes the
 * connect. The weekly job is then run once in the backend container, and the
 * card shows the copy it made. A personal Google account is refused.
 *
 * The stack runs in development mode, where the admin and hardware-key gates
 * stand down, so the pinned user reaches the routes as an administrator would.
 */

import { execFileSync } from "node:child_process"
import { fileURLToPath } from "node:url"

import type { Page } from "@playwright/test"
import { ApiError, type ApiClient } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { googleDrive } from "../fixtures/googleDrive"

const COMPOSE_FILE = fileURLToPath(new URL("../../../docker-compose.e2e.yml", import.meta.url))
const EXPORT_URL = "/dashboard/settings/export"
const WORKSPACE_ACCOUNT = "admin@practice.example.test"
const WORKSPACE_DOMAIN = "practice.example.test"

interface DriveCopyStatus {
  connected: boolean
  attestation: { version: string; text: string }
}

/** Start each test with the practice's Drive not connected. */
async function forgetDrive(api: ApiClient): Promise<void> {
  try {
    await api.delete("/api/admin/drive-copy")
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) throw error
  }
}

/** The weekly job, run now, as a deployment's scheduler runs it. */
function runDriveCopyJob(): void {
  execFileSync(
    "docker",
    [
      "compose",
      "-f",
      COMPOSE_FILE,
      "exec",
      "-T",
      "backend",
      "python",
      "-m",
      "backend.app.jobs.practice_drive_copy",
    ],
    { encoding: "utf8" },
  )
}

/** Tick the agreement the status carries and press Connect. */
async function connectFromExportPage(page: Page, api: ApiClient): Promise<void> {
  const status = await api.get<DriveCopyStatus>("/api/admin/drive-copy")
  expect(status.connected).toBe(false)
  await page.goto(EXPORT_URL)
  await expect(page.getByRole("heading", { name: "Weekly copy to Google Drive" })).toBeVisible()
  await page.getByRole("checkbox", { name: status.attestation.text }).check()
  await page.getByRole("button", { name: "Connect Google Drive" }).click()
}

test.afterEach(async ({ api }) => {
  await forgetDrive(api)
})

test("an administrator connects a Workspace Drive and sees where copies go", async ({
  api,
  signedInPage: page,
}) => {
  await googleDrive.reset(WORKSPACE_ACCOUNT, WORKSPACE_DOMAIN)
  await forgetDrive(api)

  await connectFromExportPage(page, api)

  await expect(page.getByText(`in ${WORKSPACE_ACCOUNT}.`)).toBeVisible()
  await expect(page.getByText("First copy: this weekend")).toBeVisible()
  await expect(page.getByText(/Last copy/)).toHaveCount(0)
  // The code is dropped from the address once it is spent.
  await expect(page).toHaveURL(new RegExp(`${EXPORT_URL}$`))
  const folders = await googleDrive.files()
  expect(folders.map((f) => f.name)).toEqual(["Pablo practice copies"])
})

// Pending: the weekly job (backend.app.jobs.practice_drive_copy) is not on main yet.
test.fixme("the weekly job puts one copy in the folder and the card shows it", async ({
  api,
  signedInPage: page,
}) => {
  await googleDrive.reset(WORKSPACE_ACCOUNT, WORKSPACE_DOMAIN)
  await forgetDrive(api)
  await connectFromExportPage(page, api)
  await expect(page.getByText("First copy: this weekend")).toBeVisible()

  runDriveCopyJob()

  const files = await googleDrive.files()
  const folder = files.find((f) => f.name === "Pablo practice copies")
  const copies = files.filter((f) => f.parent === folder?.id)
  expect(copies, "one copy in the folder").toHaveLength(1)
  expect(copies[0].mimeType).toBe("application/zip")
  expect(copies[0].size).toBeGreaterThan(0)

  await page.reload()
  const today = await page.evaluate(() =>
    new Date().toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }),
  )
  await expect(page.getByText(`Last copy: ${today}`)).toBeVisible()
  await expect(page.getByText("First copy: this weekend")).toHaveCount(0)
})

test("a personal Google account is refused and nothing is connected", async ({
  api,
  signedInPage: page,
}) => {
  await googleDrive.reset("someone@gmail.example.test", null)
  await forgetDrive(api)

  await connectFromExportPage(page, api)

  await expect(
    page.getByText(
      "This needs a Google Workspace account. A personal Gmail account can't hold practice records.",
    ),
  ).toBeVisible()
  await expect(page.getByRole("button", { name: "Connect Google Drive" })).toBeVisible()
  const status = await api.get<DriveCopyStatus>("/api/admin/drive-copy")
  expect(status.connected).toBe(false)
  expect(await googleDrive.files()).toEqual([])
})
