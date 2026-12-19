// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { signInWithCustomToken } from "firebase/auth"
import { getFirebaseAuth } from "@/lib/firebase"
import { errorCode } from "@/lib/errors/errorCode"

/**
 * Exchange the token a passkey enrolment returns for a session whose ID token
 * carries the second factor. Enrolling signs the account's other sessions out,
 * so this exchange is what keeps this device signed in. Best-effort: without
 * it the user signs in again.
 */
export async function upgradeSessionWithFactorToken(
  customToken: string | null | undefined,
): Promise<void> {
  if (!customToken) return
  try {
    const credential = await signInWithCustomToken(getFirebaseAuth(), customToken)
    await credential.user.getIdToken(true)
  } catch (err) {
    console.error("passkey factor-token exchange failed", errorCode(err))
  }
}
