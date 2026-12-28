// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The words say what was done, not what is true of the file: "Scanned" is a
 * fact about the scanner, where "safe" would be a claim nothing has checked.
 */
const SCAN_WORDS: Record<string, string> = {
  clean: "Scanned",
  pending: "Scan in progress",
  infected: "Flagged by the scanner",
  unavailable: "Not scanned",
}

/**
 * What a malware scanner found on a client's upload, when one has looked.
 *
 * Renders nothing while `status` is null: no scanner is configured, and a
 * chip nothing will ever move would only be noise.
 */
export function ScanBadge({ status, testId }: { status: string | null | undefined; testId: string }) {
  if (status == null) return null
  return (
    <span
      data-testid={testId}
      className="rounded-full bg-neutral-100 px-2 py-0.5 text-xs text-neutral-600"
    >
      {SCAN_WORDS[status] ?? status}
    </span>
  )
}
