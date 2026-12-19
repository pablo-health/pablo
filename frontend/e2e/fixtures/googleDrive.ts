// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Drive the stand-in Google for the weekly Drive copy
 * (scripts/e2e/fake_google_drive.py): pick the account a connect lands on,
 * and read back the folders and files the backend made there.
 */

import { GOOGLE_DRIVE_URL } from "./stack"

export interface DriveFile {
  id: string
  name: string
  mimeType: string
  parent: string | null
  size: number
}

async function call<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  const response = await fetch(`${GOOGLE_DRIVE_URL}${path}`, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    throw new Error(`fake google drive ${method} ${path} → ${response.status} ${await response.text()}`)
  }
  return (await response.json()) as T
}

export const googleDrive = {
  /** Start over as one account; a null `hostedDomain` is a personal Gmail account. */
  async reset(email: string, hostedDomain: string | null): Promise<void> {
    await call("POST", "/_fake/reset", { email, hosted_domain: hostedDomain })
  },

  /** Everything in the account's Drive, folders included. */
  async files(): Promise<DriveFile[]> {
    return (await call<{ files: DriveFile[] }>("GET", "/_fake/drive")).files
  },
}
