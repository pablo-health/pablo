// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

export type AuthErrorVariant = "sign-in" | "sign-up" | "google" | "mfa" | "verify-email"

/**
 * Sentinel values for outcomes that aren't simple error strings.
 * - "noop" means the caller should silently ignore (e.g. user dismissed popup).
 * - "mfa-required" means the caller should enter the MFA challenge flow.
 * - "popup-blocked" means the caller should fall back to redirect sign-in
 *   (or display the returned message, depending on platform).
 */
export type AuthErrorOutcome =
  | { kind: "message"; message: string }
  | { kind: "noop" }
  | { kind: "mfa-required" }
  | { kind: "popup-blocked" }

/** Shown for every failed password sign-in, whether or not the account exists. */
export const INVALID_CREDENTIALS_MESSAGE =
  "Invalid email or password. If you signed up with Google, use the “Continue with Google” button above."

function extractCodeMessage(err: unknown): { code: string | undefined; message: string | undefined } {
  const e = err as { code?: string; message?: string }
  return { code: e?.code, message: e?.message }
}

/**
 * Firebase's `auth/internal-error` often wraps a backend HttpsError
 * whose user-facing message is embedded as JSON inside `err.message`.
 * Example: `Firebase: An internal error has occurred ({"error":{"code":500,
 *   "message":"Unable to verify authorization. Please try again later.",
 *   "errors":[...]}}). (auth/internal-error).`
 * Surface that inner message when present — it's what the blocking
 * function actually threw and is far more actionable than the generic
 * Firebase wrapper. THERAPY-ivmo.
 */
function extractInnerHttpsErrorMessage(message: string | undefined): string | undefined {
  if (!message) return undefined
  const m = message.match(/\{[^{}]*"message"\s*:\s*"([^"]+)"/)
  return m?.[1]
}

export function firebaseAuthErrorOutcome(err: unknown, variant: AuthErrorVariant): AuthErrorOutcome {
  const { code, message } = extractCodeMessage(err)

  if (code === "auth/multi-factor-auth-required") {
    return { kind: "mfa-required" }
  }

  if (code === "auth/popup-closed-by-user" || code === "auth/cancelled-popup-request") {
    return { kind: "noop" }
  }

  if (code === "auth/popup-blocked") {
    return { kind: "popup-blocked" }
  }

  // The user proved control of the Google account but an email/password
  // account already exists for the same address. Safe to name the method —
  // they own the email, so this doesn't leak account existence to a stranger.
  if (code === "auth/account-exists-with-different-credential") {
    return {
      kind: "message",
      message:
        "You already have an account with this email created using a password. Sign in with your email and password below.",
    }
  }

  if (code === "auth/blocking-function-error-response") {
    const fallback = variant === "sign-up" ? "Sign-up blocked by administrator." : "Sign-in blocked by administrator."
    return { kind: "message", message: message || fallback }
  }

  // Firebase wraps blocking-function HttpsError("internal", ...) and
  // anything else our identity service responds with non-2xx as
  // auth/internal-error. The bare code is opaque to end users; the
  // wrapped HttpsError message — when present — is actionable.
  if (code === "auth/internal-error") {
    const inner = extractInnerHttpsErrorMessage(message)
    if (inner) return { kind: "message", message: inner }
    return {
      kind: "message",
      message:
        variant === "sign-up"
          ? "We couldn't complete your sign-up just now. Double-check your email, then try again — if it keeps failing, contact your administrator."
          : "Authorization service didn't respond. Please try again in a moment.",
    }
  }

  if (variant === "sign-up") {
    if (code === "auth/email-already-in-use") {
      return { kind: "message", message: "An account with this email already exists. Try signing in." }
    }
    if (code === "auth/weak-password" || code === "auth/password-does-not-meet-requirements") {
      return { kind: "message", message: "Password must be at least 15 characters." }
    }
    if (code === "auth/admin-restricted-operation") {
      return { kind: "message", message: "Sign-up is restricted. Please contact your administrator." }
    }
    return { kind: "message", message: `Sign-up failed (${code || "unknown"}). Please try again.` }
  }

  if (variant === "mfa") {
    if (code === "auth/invalid-verification-code") {
      return { kind: "message", message: "Invalid verification code. Please try again." }
    }
    return { kind: "message", message: "MFA verification failed. Please try again." }
  }

  if (variant === "verify-email") {
    if (code === "auth/too-many-requests") {
      return {
        kind: "message",
        message: "Too many verification attempts. Please wait a few minutes and try again.",
      }
    }
    if (code === "auth/network-request-failed") {
      return {
        kind: "message",
        message: "Network error. Please check your connection and try again.",
      }
    }
    return {
      kind: "message",
      message: `Failed to send verification email (${code || "unknown"}). Please wait a minute and try again.`,
    }
  }

  if (
    code === "auth/invalid-credential" ||
    code === "auth/user-not-found" ||
    code === "auth/wrong-password" ||
    code === "auth/user-disabled"
  ) {
    // Shown for every failed credential regardless of whether the account
    // exists, so the Google nudge can't be used to probe account existence.
    return { kind: "message", message: INVALID_CREDENTIALS_MESSAGE }
  }
  if (code === "auth/too-many-requests") {
    return { kind: "message", message: "Too many attempts. Please try again later." }
  }
  if (code === "auth/network-request-failed") {
    return { kind: "message", message: "Network error. Please check your connection and try again." }
  }

  if (variant === "google") {
    return { kind: "message", message: `Google sign-in failed (${code || "unknown"}). Please try again.` }
  }

  return { kind: "message", message: "Login failed. Please try again." }
}
