# Card-processor dispute events: captured fixtures

Captured 2026-12-03 from Stripe in test mode: one payment made with Stripe's
dispute test card, which opened a dispute (`charge.dispute.created`, status
`needs_response`); Stripe's documented winning evidence was then submitted and
the dispute closed (`charge.dispute.closed`, status `won`). Both events were
printed verbatim and scrubbed. `livemode` is `false` in both.

Scrubbing:

* Every Stripe id (event, dispute, charge, PaymentIntent, balance transaction,
  request) is replaced with a stable fake that keeps its prefix.
* Each entry of `balance_transactions` keeps only `id`, `object`, `amount`,
  `currency`, `reporting_category` and `type`.
* The free-text `evidence.product_description` is replaced.

Everything else, including key order, nulls and timestamps, is as delivered.

What the tests read these for: the Dispute arrives unexpanded, so `charge` is
a bare id, and it carries `payment_intent` and an empty `metadata`. A charge
made on the platform account has no top-level `account` on the event. If the
processor changes that shape, re-capture these files rather than editing them
to fit.
