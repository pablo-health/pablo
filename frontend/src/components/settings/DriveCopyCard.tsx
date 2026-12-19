// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice > Export, second card: the weekly copy to the practice's Google
 * Drive. Everything it says comes from the status the deployment reports;
 * the agreement text included. Hidden when the deployment does not offer it.
 */

"use client"

import { Suspense, useEffect, useRef, useState } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useRouter, useSearchParams } from "next/navigation"
import { SettingsCard } from "./ui"
import { adminRefusal } from "./adminRefusal"
import { useAuth } from "@/lib/auth-context"
import { ApiError } from "@/lib/api/client"
import {
  completeDriveCopyConnect,
  disconnectDriveCopy,
  getDriveCopyStatus,
  startDriveCopyConnect,
  type DriveCopyStatus,
} from "@/lib/api/driveCopy"
import { queryKeys } from "@/lib/api/queryKeys"
import { formatDate } from "@/lib/dates"

const UNTICKED = "Tick the box to confirm your agreement with Google."
const WORKSPACE_REQUIRED =
  "This needs a Google Workspace account. A personal Gmail account can't hold practice records."

function codeOf(error: unknown): string | undefined {
  return error instanceof ApiError ? error.code : undefined
}

/** What a failed connect, at either end of the round trip, means to the administrator. */
function connectMessage(error: unknown): string {
  const refusal = adminRefusal(error, "connect Google Drive")
  if (refusal) return refusal
  switch (codeOf(error)) {
    case "WORKSPACE_ACCOUNT_REQUIRED":
      return WORKSPACE_REQUIRED
    case "DRIVE_ACCESS_NOT_GRANTED":
      return "Google didn't give Pablo access to Drive. Connect again and allow it."
    case "CONNECT_EXPIRED":
      return "That took too long. Connect again."
    case "ATTESTATION_OUTDATED":
      return "The agreement has changed. Read it again and tick the box."
    default:
      return "Google Drive didn't connect. Try again."
  }
}

const KEY = queryKeys.admin.driveCopy()

export function DriveCopyCard() {
  const status = useQuery({ queryKey: KEY, queryFn: getDriveCopyStatus, retry: false })
  const [message, setMessage] = useState<string | null>(null)

  return (
    <>
      <Suspense fallback={null}>
        <DriveCopyReturn onMessage={setMessage} />
      </Suspense>
      {status.data?.available && (
        <DriveCopyBody status={status.data} message={message} onMessage={setMessage} />
      )}
    </>
  )
}

/** Spends the code Google sends the administrator back with, once. */
function DriveCopyReturn({ onMessage }: { onMessage: (message: string | null) => void }) {
  const searchParams = useSearchParams()
  const router = useRouter()
  const queryClient = useQueryClient()
  const { user, loading } = useAuth()
  const code = searchParams.get("code")
  const state = searchParams.get("state") ?? ""
  const cancelledAtGoogle = searchParams.get("error")
  const spent = useRef<string | null>(null)

  useEffect(() => {
    const key = code ?? cancelledAtGoogle
    if (!key || spent.current === key) return
    // The return is a full page load: wait for the session, or the one-use
    // code is spent on a request with no Authorization header.
    if (loading || !user) return
    spent.current = key
    const done = () => router.replace(window.location.pathname)
    if (!code) {
      onMessage("Google Drive wasn't connected.")
      done()
      return
    }
    completeDriveCopyConnect(code, state)
      .then(async (connected) => {
        await queryClient.cancelQueries({ queryKey: KEY })
        queryClient.setQueryData(KEY, connected)
      })
      .catch(async (error: unknown) => {
        if (codeOf(error) === "ALREADY_CONNECTED") {
          await queryClient.invalidateQueries({ queryKey: KEY })
          return
        }
        onMessage(connectMessage(error))
      })
      .finally(done)
  }, [code, state, cancelledAtGoogle, loading, user, onMessage, queryClient, router])

  return null
}

interface BodyProps {
  status: DriveCopyStatus
  message: string | null
  onMessage: (message: string | null) => void
}

function DriveCopyBody({ status, message, onMessage }: BodyProps) {
  const queryClient = useQueryClient()
  const [agreed, setAgreed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const agreement = useRef<HTMLInputElement>(null)
  const reconnect = status.connected && status.status === "reconnect_needed"
  const showConnect = !status.connected || reconnect

  const refresh = () => queryClient.invalidateQueries({ queryKey: KEY })

  const connect = async () => {
    if (busy) return
    if (!agreed) {
      onMessage(UNTICKED)
      agreement.current?.focus()
      return
    }
    setBusy(true)
    onMessage(null)
    try {
      // A grant Google withdrew still holds the practice's one connection;
      // forget it so the new one can take its place.
      if (reconnect) await disconnectDriveCopy()
      window.location.assign(await startDriveCopyConnect(status.attestation.version))
    } catch (error) {
      if (codeOf(error) === "ATTESTATION_OUTDATED") setAgreed(false)
      if (codeOf(error) !== "ALREADY_CONNECTED") onMessage(connectMessage(error))
      await refresh()
      setBusy(false)
    }
  }

  const disconnect = async () => {
    setBusy(true)
    onMessage(null)
    try {
      await disconnectDriveCopy()
      setConfirming(false)
    } catch (error) {
      onMessage(adminRefusal(error, "disconnect Google Drive") ?? "Couldn't disconnect. Try again.")
    }
    await refresh()
    setBusy(false)
  }

  return (
    <SettingsCard title="Weekly copy to Google Drive">
      {status.connected ? (
        <ConnectedLines status={status} />
      ) : (
        <p className="text-sm text-muted-foreground">
          Every week, a copy of everything in this practice goes to a folder in your Google
          Workspace Drive.
        </p>
      )}

      {showConnect && (
        <div className="mt-4 space-y-3">
          <label htmlFor="drive-copy-agreement" className="flex items-start gap-2 text-sm text-foreground">
            <input
              ref={agreement}
              type="checkbox"
              id="drive-copy-agreement"
              className="mt-0.5 h-4 w-4"
              checked={agreed}
              onChange={(e) => {
                setAgreed(e.target.checked)
                if (e.target.checked && message === UNTICKED) onMessage(null)
              }}
            />
            <span>{status.attestation.text}</span>
          </label>
          <button
            type="button"
            onClick={connect}
            className="rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
          >
            Connect Google Drive
          </button>
        </div>
      )}

      {status.connected && (
        <div className="mt-4 text-sm">
          {confirming ? (
            <div className="space-y-2">
              <p>Disconnect Google Drive? Copies already in your Drive stay there.</p>
              <div className="flex gap-3">
                <button
                  type="button"
                  onClick={disconnect}
                  disabled={busy}
                  className="rounded-lg border border-border px-3 py-1.5 font-medium"
                >
                  Disconnect
                </button>
                <button type="button" onClick={() => setConfirming(false)} className="px-3 py-1.5">
                  Keep it connected
                </button>
              </div>
            </div>
          ) : (
            <button type="button" onClick={() => setConfirming(true)} className="text-primary underline">
              Disconnect
            </button>
          )}
        </div>
      )}

      {message && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {message}
        </p>
      )}
    </SettingsCard>
  )
}

/** Where copies go and how the last one went, only as the status reports it. */
function ConnectedLines({ status }: { status: DriveCopyStatus }) {
  const lastCopy = status.last_success_at ? formatDate(status.last_success_at) : null
  return (
    <div className="space-y-1 text-sm">
      <p>
        Copies go to{" "}
        {status.folder_url ? (
          <a href={status.folder_url} target="_blank" rel="noreferrer" className="text-primary underline">
            the Pablo practice copies folder
          </a>
        ) : (
          "the Pablo practice copies folder"
        )}{" "}
        in {status.account_email}.
      </p>
      {status.status === "never_run" && <p>First copy: this weekend</p>}
      {status.status === "ok" && lastCopy && <p>Last copy: {lastCopy}</p>}
      {status.status === "failing" && <p>The last copy didn&apos;t finish.</p>}
      {status.status === "reconnect_needed" && (
        <p>Reconnect Google Drive to keep weekly copies going.</p>
      )}
      {(status.status === "failing" || status.status === "reconnect_needed") && lastCopy && (
        <p>Last complete copy: {lastCopy}</p>
      )}
    </div>
  )
}
