# Design — Melio ↔ Clio Bridge

Phase 1 scaffold design notes: data flows, the mapping and idempotency
schemes that keep the two systems consistent, error handling, security
posture, and the open questions that must be answered (in Melio's sandbox)
before production use.

## Systems and boundaries

| System | Role | Access |
| --- | --- | --- |
| Clio Manage API v4 | System of record for matters and costs | OAuth 2.0 authorization-code flow; base `https://app.clio.com/api/v4` |
| Melio Payouts API | Money movement: card/bank → check/ACH to vendors | `api-key` header + `Melio-Entity-Id` header; sandbox `https://api.staging01.melio.com/v2`, production `https://api.melio.com/v2` |
| Bridge (this repo) | Glue + local state | FastAPI service; SQLite store |
| Clio Accounting | Firm's books | **Not integrated directly** — it consumes Clio Manage data natively, so writing correct Manage expense entries is sufficient |

Hard rule, enforced by design rather than by policy text: payments are
funded from a single configured **operating** account
(`MELIO_FUNDING_ACCOUNT_ID` or a per-request operating account ID). There
is no trust-account code path.

## Flow 1 — Pay-from-Clio (`POST /pay`)

```
firm user                bridge                     Melio
    │  matter, vendor,       │                          │
    │  amount, billable ───► │                          │
    │                        │  find vendor account     │
    │                        │  by externalId ─────────►│
    │                        │  (create if missing)     │
    │                        │  POST /payments          │
    │                        │  Idempotency-Key: <uuid>  │
    │                        │  externalId = matter_id ─►│
    │                        │  record pending payment  │
    │                        │  in local store          │
    │  payment id, status ◄──│                          │
```

1. Resolve the funding account: request value, else
   `MELIO_FUNDING_ACCOUNT_ID`. Missing → `400` before any API call.
2. Convert dollars → integer cents via `Decimal` (`app/money.py`).
3. Get-or-create the vendor's Melio external account (see mapping scheme).
4. Create the payment with `externalId = str(matter_id)`.
5. Persist the payment in the local store with status, vendor, memo, and
   the **billable flag** — the Melio payment object cannot carry the
   billable choice, so the store is its only home.

The expense is *not* written to Clio here: the money has not moved yet.

## Flow 2 — Sync (`POST /sync`)

```
bridge                     Melio                      Clio
  │  GET /payments (newest first)                       │
  │ ────────────────────────►│                          │
  │  for each payment:       │                          │
  │    upsert local state (status, amount, matter)      │
  │    if completed AND has matter AND no activity yet: │
  │      POST /activities.json (ExpenseEntry) ─────────►│
  │      record melio payment id → clio activity id     │
```

A payment is expensed only when **all three** hold:

1. Its Melio status is a completed status (`app/melio_client.py`:
   `COMPLETED_STATUSES` — see open questions).
2. It maps to a matter (its `externalId`, or the matter recorded at
   `/pay` time).
3. The local store has **no** `clio_activity_id` for it yet.

The Clio note is built as
`"<vendor> — paid via Melio; Melio payment <pay_id>[; <memo>]"`, the date
is the payment's creation date, and `non_billable` is the negation of the
stored billable flag (default: billable).

## Mapping scheme

Melio resources accept an `externalId`, unique per partner per resource
type. The bridge uses two namespaces:

| Resource | externalId | Example |
| --- | --- | --- |
| Payment | the Clio matter ID, as a string | `"12345"` |
| Vendor external account | `vendor:<slugified name>` | `"vendor:kern-county-probate-referee"` |

Consequences:

- Any Melio payment can be attributed to a matter without consulting the
  local store — the store is a cache and an idempotency ledger, not the
  source of the mapping.
- Vendor accounts are naturally deduplicated: get-or-create first looks
  the account up by `externalId`, so repeat payments reuse it. The store
  also caches `vendor_key → acct id` to save the lookup.

## Idempotency strategy

Three independent layers, because each system can be retried separately:

1. **Melio writes.** `POST /payments` requires an `Idempotency-Key`. The
   client generates a fresh UUID per intended payment; a caller retrying
   one specific payment can pass the same key and Melio replays the
   original response instead of paying twice.
2. **Clio writes.** The store's `payments.clio_activity_id` column is the
   gate: `/sync` checks it before writing and sets it immediately after a
   successful `POST /activities.json`. A crash between the Clio write and
   the local mark is the one residual double-post window; it is accepted
   for Phase 1 (single-process, low volume) and called out here rather
   than hidden. A Phase 2 hardening is to reconcile by searching Clio
   activities for the Melio payment ID embedded in every expense note
   before writing.
3. **State merges.** `Store.upsert_payment` never lets a later, poorer
   record overwrite a richer one: `None` fields don't clobber, and
   `clio_activity_id` is never cleared by an upsert.

## Error handling

- **Melio / Clio 4xx–5xx** are wrapped (`MelioError` / `ClioError`,
  carrying status and body) and surfaced as `502` with the upstream
  detail — the caller sees what the API actually said.
- **Network failures** (`httpx.HTTPError`) → `502`.
- **Clio not connected** (no OAuth token) during `/sync` → `409` with an
  instruction to connect; payments already fetched are still recorded
  locally, so reconnecting and re-running `/sync` resumes cleanly.
- **Validation** is at the edge: `/pay` rejects non-positive amounts and a
  missing funding account before any external call; a failed `/pay`
  records nothing.
- A `/sync` run that fails midway leaves earlier payments in the run
  correctly expensed and the rest untouched — re-running is always safe.

## Security notes

- **Secrets live in environment variables only** (`CLIO_CLIENT_SECRET`,
  `MELIO_API_KEY`, …). `.env` is git-ignored; `.env.example` contains
  placeholders. No credential is logged, returned by any endpoint, or
  written to the SQLite store.
- **Clio OAuth tokens** are held in memory on the client instance in
  Phase 1. That is a deliberate scaffold simplification: restarting the
  service means reconnecting Clio. Phase 2 must persist tokens encrypted
  at rest with refresh handling (Clio refresh tokens rotate).
- The service has **no authentication of its own** in Phase 1 and is
  meant to run on localhost / a private network for a single firm. Do not
  expose it publicly before adding auth — it can move money.
- `MELIO_ENV` defaults to **sandbox**; production requires an explicit
  opt-in, so a misconfigured deploy cannot move real money by accident.
- The SQLite file contains matter IDs, vendor names, and amounts — treat
  it as firm-confidential data (it is git-ignored by default).

## Open questions (verify in the Melio sandbox before production)

1. **Consumer web-app visibility.** Are payments a firm makes in Melio's
   regular web app visible through the Payouts API (`GET /payments`) under
   the same entity? If yes, Flow 2 expenses them automatically and Phase
   2's assignment UI is straightforward. If the Payouts API only sees
   API-originated payments, web-app payments need another capture path
   (e.g. Melio's accounting sync or manual entry), and Flow 2 covers
   API-originated payments only.
2. **Payment lifecycle vocabulary — RESOLVED from Melio's published API
   docs (developers.melio.com, read 2026-12-21).** The status set is
   `scheduled` → `in-progress` → one of `completed` / `failed` /
   `canceled`. Critically, `completed` means **funds reached the payee**:
   for paper checks, Melio's docs state this means "the check was
   deposited and cleared, not just mailed." Checks stay `in-progress`
   until they clear (days to weeks), and a check the payee never deposits
   is **canceled after 90 days with an automatic refund** to the
   originating account. The payment object carries a `tracking` object —
   for checks: `checkNumber`, `mailedAt`, `clearedAt` — so "mailed but
   not yet cashed" is observable before completion. Pin
   `COMPLETED_STATUSES` to exactly `{"completed"}`; posting the Clio
   expense at `completed` therefore means the vendor actually got paid.
   Design consequence still to decide: while a check is `in-progress`,
   the cost does not yet appear in Clio. An alternative trigger (post at
   `tracking.mailedAt`, annotate with the cleared date later) would show
   costs earlier but then needs a reversal path for voided and
   90-day-canceled checks. Sandbox work should still confirm the enum
   values on the wire.
3. **Check payee details.** Creating an external account payable by paper
   check presumably requires the vendor's mailing address; confirm what
   Melio collects itself during payee onboarding vs what the create call
   must supply, and extend `create_external_account` accordingly.
4. **Card funding via API.** Confirm a card can be an internal
   (originating) account through the Payouts API, and what the card fee
   is on API-originated payments vs the consumer product.
5. **Account lookup semantics.** `find_external_account` relies on
   `GET /accounts?externalId=` returning matches; confirm the parameter
   and response envelope in the sandbox.
6. **Clio Accounting confirmation.** Verify with Clio that API-created
   `ExpenseEntry` activities flow into Clio Accounting exactly as
   UI-created ones do (expected — Accounting reads Manage data — but
   worth one confirmation before any firm relies on it).
