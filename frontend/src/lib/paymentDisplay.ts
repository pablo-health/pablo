// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Display helpers for the card on file and the charge ledger.
 *
 * The backend deliberately stores the processor's own token on a failed charge
 * and writes no copy of its own, so turning a token into a sentence is this
 * side's job and it happens once, here.
 */

import { formatCents } from "@/lib/money"
import { sessionWords, type PeopleWords } from "@/lib/peopleTerm"
import type {
  CardOnFileResponse,
  ChargeKind,
  ChargeResponse,
  PaymentMethod,
} from "@/types/payments"

/** `visa` -> `Visa`, `amex` -> `Amex`; unknown brands pass through capitalised. */
export function formatCardBrand(brand: string | null): string {
  if (!brand) return "Card"
  return brand.charAt(0).toUpperCase() + brand.slice(1)
}

/** `Visa •••• 4242` — the whole of what is knowable about a stored card. */
export function formatCard(card: Pick<CardOnFileResponse, "brand" | "last4">): string {
  return `${formatCardBrand(card.brand)} •••• ${card.last4 ?? "????"}`
}

/** `04/2030`, or an em dash when the processor reported no expiry. */
export function formatCardExpiry(card: CardOnFileResponse): string {
  if (!card.exp_month || !card.exp_year) return "—"
  return `${String(card.exp_month).padStart(2, "0")}/${card.exp_year}`
}

export interface ChargeStatusBadge {
  label: string
  className: string
}

export function chargeStatusBadge(status: string): ChargeStatusBadge {
  switch (status) {
    case "succeeded":
      return { label: "Paid", className: "bg-secondary-100 text-secondary-700" }
    case "failed":
      return { label: "Declined", className: "bg-red-100 text-red-800" }
    default:
      return { label: "Pending", className: "bg-yellow-100 text-yellow-800" }
  }
}

/**
 * The processor's decline codes, in words.
 *
 * Only the codes a clinician can act on differently are spelled out; anything
 * else falls back to the raw token rather than a reassuring guess, because
 * showing the code lets somebody look it up and inventing copy does not. The
 * fallback also covers the case where the processor gave no code at all and
 * the backend recorded the intent's own status instead.
 */
function declineReasons(people: PeopleWords): Record<string, string> {
  const confirm = `The bank wants the ${people.one} to confirm this charge, which a saved card cannot do. Ask them to pay another way.`
  return {
    insufficient_funds: "The card has insufficient funds.",
    card_declined: "The card was declined.",
    generic_decline: "The card was declined.",
    expired_card: "The card has expired.",
    incorrect_cvc: "The card's security code was rejected.",
    processing_error: "The processor had an error. Trying again may work.",
    lost_card: "The card was reported lost.",
    stolen_card: "The card was reported stolen.",
    do_not_honor: "The bank declined the charge without giving a reason.",
    authentication_required: confirm,
    requires_action: confirm,
  }
}

export function declineReason(charge: ChargeResponse, people: PeopleWords): string {
  if (!charge.status_detail) return "The card was declined."
  return (
    declineReasons(people)[charge.status_detail] ??
    `The card was declined (${charge.status_detail}).`
  )
}

export function formatChargeDate(value: string): string {
  return new Date(value).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  })
}

/**
 * What a ledger row is, in words a clinician uses.
 *
 * A row's `kind` is a wire token; nobody says "patient_resp" out loud. An
 * unrecognised kind falls back to the token rather than to a friendly guess,
 * so a kind added on the server shows up as itself instead of silently
 * reading as something it is not.
 */
function chargeKindLabels(people: PeopleWords): Record<ChargeKind, string> {
  return {
    session: `${sessionWords(people.term).One} charge`,
    copay: "Copay",
    payment: "Payment",
    patient_resp: `${people.One} responsibility`,
    contractual_adjustment: "Insurance adjustment",
    write_off: "Write-off",
    credit: "Credit",
  }
}

export function chargeKindLabel(kind: string, people: PeopleWords): string {
  return chargeKindLabels(people)[kind as ChargeKind] ?? kind
}

/**
 * How the money arrived, for the ledger line.
 *
 * `card` is left unlabelled on purpose. It is what the overwhelming majority
 * of rows are, and a system that charges cards saying "card" on every line is
 * noise — the method is worth a word exactly when it is NOT the default, which
 * is the case this was added for. An unrecognised method falls back to itself
 * rather than to a friendly guess, like `chargeKindLabel` above.
 */
const PAYMENT_METHOD_LABELS: Record<Exclude<PaymentMethod, "card">, string> = {
  cash: "cash",
  check: "check",
  other: "recorded",
}

export function paymentMethodLabel(method: string | null): string | null {
  if (method === null || method === "card") return null
  return PAYMENT_METHOD_LABELS[method as Exclude<PaymentMethod, "card">] ?? method
}

/**
 * The chart header's balance line, or `null` when there is nothing to say.
 *
 * Three states, deliberately distinguished:
 *
 * * owes something — "Owes $62.00", the figure to act on;
 * * owes nothing — `null`, and the header shows no line at all. A settled
 *   client is the ordinary case, and "Owes $0.00" beside every name is noise
 *   that trains people to stop reading the line that matters;
 * * a negative balance — "Credit $10.00". The practice owes it back, and
 *   rendering it as zero would hide a refund.
 *
 * `outcomeKnown` false changes two of those three. This client's payer sends
 * its remittances to a billing service, so their share of an insured visit
 * never becomes a row here and the total is a floor:
 *
 * * a figure becomes "Owes at least $62.00", because the rest may be coming;
 * * zero stops being `null` and says so instead. Zero is the dangerous one —
 *   silence there is indistinguishable from a settled account, and a settled
 *   account is the one thing we cannot claim.
 *
 * A credit is left alone. Money the practice already took is money it took,
 * and no missing remittance makes that less true.
 */
export function formatBalanceLine(
  balanceCents: number,
  currency = "usd",
  outcomeKnown = true,
): string | null {
  if (balanceCents < 0) return `Credit ${formatCents(-balanceCents, currency)}`
  if (!outcomeKnown) {
    return balanceCents === 0
      ? "Balance tracked elsewhere"
      : `Owes at least ${formatCents(balanceCents, currency)}`
  }
  if (balanceCents === 0) return null
  return `Owes ${formatCents(balanceCents, currency)}`
}

/** The fee line shown before a card charge; `null` when there is no fee. */
export function platformFeeLine(bps: number, cents: number, currency = "usd"): string | null {
  if (bps <= 0) return null
  return `A ${bps / 100}% platform fee (${formatCents(cents, currency)}) comes out of this payment.`
}
