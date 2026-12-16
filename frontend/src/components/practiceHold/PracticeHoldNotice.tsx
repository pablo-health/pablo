// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { Fragment } from "react"
import Image from "next/image"
import { useRouter } from "next/navigation"
import { useQueryClient } from "@tanstack/react-query"
import { signOutAndClear } from "@/lib/auth/signOutAndClear"
import type { HoldVerificationField } from "@/lib/api/practiceHold"
import { messageParts } from "@/lib/practiceHold"
import { HoldVerificationForm } from "./HoldVerificationForm"

/**
 * What a member of a practice on hold sees instead of the app: the operator's
 * message, with any email address in it as a link, the hold's self-service
 * form when it has one, and a way to sign out.
 */
export function PracticeHoldNotice({
  message,
  verification = null,
}: {
  message: string
  verification?: HoldVerificationField[] | null
}) {
  const router = useRouter()
  const queryClient = useQueryClient()

  return (
    <div className="card space-y-6 p-8 text-center">
      <h1 className="sr-only">Access paused</h1>
      <div className="relative mx-auto h-32 w-32">
        <Image src="/pablo-rest.webp" alt="" fill sizes="128px" className="object-contain" priority />
      </div>
      <p className="text-lg text-neutral-800">
        {messageParts(message).map((part, i) =>
          "email" in part ? (
            <a key={i} href={`mailto:${part.email}`} className="font-medium text-primary-700 underline">
              {part.email}
            </a>
          ) : (
            <Fragment key={i}>{part.text}</Fragment>
          ),
        )}
      </p>
      {verification && <HoldVerificationForm fields={verification} />}
      <button
        type="button"
        onClick={() => void signOutAndClear(queryClient, router, "/login")}
        className="text-sm text-neutral-500 underline hover:text-neutral-700"
      >
        Sign out
      </button>
    </div>
  )
}
