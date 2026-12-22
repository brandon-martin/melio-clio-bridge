# Melio ↔ Clio Bridge

**Pay vendor invoices by card through Melio — and have the cost land on the right Clio matter automatically.**

A small open-source bridge between [Melio](https://melio.com) (B2B payments)
and [Clio Manage](https://www.clio.com) (law practice management), built for
solo and small law firms.

## The problem

Law firms advance vendor costs constantly — probate referees, process
servers, court reporters, experts, filing services. Many of those vendors
only take checks. Paying them is a two-system chore:

1. Write the check (or find a card-to-check service), and
2. *Separately* remember to record the cost as an expense entry on the
   client's matter in Clio — in the right amount, on the right matter,
   flagged billable or absorbed.

Step 2 is the one that gets skipped, mistyped, or double-entered, and it's
the one that decides whether the firm recovers the cost.

Melio already solves the payment half nicely: pay by credit card, and
Melio mails the vendor a paper check. But Melio has no Clio integration —
it syncs with QuickBooks, Xero, and NetSuite, not with the system where a
law firm's matters live.

## What the bridge does

```
Clio matter ──► POST /pay ──► Melio payment (card-funded, check delivered)
                                   │  externalId = Clio matter ID
                                   ▼
                            payment completes
                                   │
POST /sync ──► bridge sees it ──► Clio ExpenseEntry on that matter
                                   (exactly once — see idempotency)
                                   │
                                   ▼
                        Clio Accounting picks it up
                        natively from Clio Manage
```

- **Pay from a matter.** Give the bridge a matter ID, a vendor, and an
  amount. It creates (or reuses) the vendor's Melio payee account and
  creates a payment stamped with `externalId = <Clio matter ID>`, so the
  payment is traceable to its matter from both systems.
- **Sync expenses back.** The bridge lists recent Melio payments. Every
  *completed* payment that carries a matter stamp gets exactly one
  hard-cost `ExpenseEntry` in Clio Manage — amount converted from Melio's
  cents, vendor and Melio payment ID in the note, billable or non-billable
  as chosen when the payment was made.
- **Clio Accounting just works.** Clio Accounting is fed by Clio Manage
  data, so expenses written to Manage flow into the firm's books with no
  separate accounting integration.

## Trust safety — the one hard rule

> **The bridge pays from the firm's OPERATING funds only. Never trust.**

Vendor costs are paid out of operating and recorded on the matter as hard
costs. The bridge has no trust-account code path at all: the funding
account is a single configured operating account, and nothing in the
design reads from, writes to, or disburses client trust funds. If you
adapt this code, keep it that way.

## Idempotency

Double-posting a client cost is worse than missing one, so the bridge is
built to make it impossible:

- Every Melio `POST /payments` carries an `Idempotency-Key`.
- A local SQLite store maps `melio payment id → clio activity id`. The
  sync flow checks the map *before* writing and records the activity ID
  immediately after. Run `/sync` ten times; a payment is expensed once.

## Status

**Phase 1 — scaffold (v0.1.0).** The full pay → sync → expense loop is
implemented and covered by tests that run entirely against mocks — no real
API calls, no credentials needed to read or test the code. Payload shapes
follow Melio's published Payouts API resource model and Clio API v4, and
still need verification against Melio's sandbox before production use
(see [DESIGN.md](DESIGN.md) for open questions).

### Roadmap

- **Phase 2** — Sync/assignment UI: a small web page listing Melio
  payments (including ones made in Melio's own web app, if the Payouts
  API exposes them — an open question), with one-click matter assignment;
  persisted/refreshable Clio OAuth tokens.
- **Phase 3** — Clio App Directory listing: security & compliance review,
  demo, and a public listing so other firms can install it.

## Setup (overview)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in your own credentials; never commit .env
uvicorn app.main:app --reload
```

You will need:

- A **Clio developer application** (client ID/secret) with a redirect URI
  pointing at the bridge's `/oauth/clio/callback`. Connect once via
  `GET /connect/clio`.
- A **Melio Payouts API key** and entity ID. `MELIO_ENV` defaults to
  `sandbox` — production must be opted into explicitly.
- `MELIO_FUNDING_ACCOUNT_ID`: the Melio internal account (`acct_...`) for
  your firm's **operating** bank account or card.

Then:

```bash
# Pay a vendor $250 on matter 12345 (billable hard cost)
curl -X POST localhost:8000/pay -H 'Content-Type: application/json' \
  -d '{"matter_id": 12345, "vendor_name": "Kern County Probate Referee", "amount": 250.00}'

# Expense every completed payment onto its matter
curl -X POST localhost:8000/sync -H 'Content-Type: application/json' -d '{}'
```

## Tests

```bash
pytest
```

All tests use `httpx.MockTransport` or injected fake clients — they make
no network calls and need no credentials.

## Architecture

| File | Responsibility |
| --- | --- |
| `app/main.py` | FastAPI service: `/health`, Clio OAuth, `/pay`, `/sync`, `/payments` |
| `app/melio_client.py` | Melio Payouts API client (accounts, payments, idempotency keys) |
| `app/clio_client.py` | Clio Manage API v4 client (OAuth, matters, expense entries) |
| `app/store.py` | SQLite store: payment → activity map, vendor accounts |
| `app/money.py` | Exact Decimal dollar ↔ cent conversion |
| `app/config.py` | Environment-based configuration; sandbox by default |

Design notes, data flows, and open questions live in
[DESIGN.md](DESIGN.md).

## License

GNU AGPLv3 — see [LICENSE](LICENSE). Copyright © Law Office of Brandon Martin.

*Not affiliated with Melio or Clio. "Melio" and "Clio" are trademarks of
their respective owners.*
