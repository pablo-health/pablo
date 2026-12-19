// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { del, get, post } from "./client"

export type DriveCopyState = "ok" | "never_run" | "failing" | "reconnect_needed" | "off"

/** The weekly copy to the practice's Google Drive, as the deployment reports it. */
export interface DriveCopyStatus {
  available: boolean
  connected: boolean
  account_email: string | null
  folder_url: string | null
  last_success_at: string | null
  last_run_at: string | null
  status: DriveCopyState
  /** The statement an administrator agrees to when connecting; shown as given. */
  attestation: { version: string; text: string }
}

/** Where Google sends the administrator back to, with a code or an error. */
export const DRIVE_COPY_RETURN_PATH = "/dashboard/settings/export"

export function getDriveCopyStatus(): Promise<DriveCopyStatus> {
  return get<DriveCopyStatus>("/api/admin/drive-copy")
}

/** Start the connect: the Google page to send the administrator to. */
export async function startDriveCopyConnect(attestationVersion: string): Promise<string> {
  const response = await post<{ authorization_url: string }>("/api/admin/drive-copy/connect", {
    attestation_version: attestationVersion,
  })
  return response.authorization_url
}

/** Finish the connect with what Google sent back; answers the new status. */
export function completeDriveCopyConnect(code: string, state: string): Promise<DriveCopyStatus> {
  const query = new URLSearchParams({ code, state })
  return get<DriveCopyStatus>(`/api/admin/drive-copy/callback?${query}`)
}

export function disconnectDriveCopy(): Promise<void> {
  return del<void>("/api/admin/drive-copy")
}
