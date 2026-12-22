# Changelog

All notable changes to this project are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/).

## [0.1.0] — 2026-12-21

### Added

- Phase 1 scaffold of the Melio ↔ Clio bridge (FastAPI + httpx, SQLite
  local state), for single-firm private use.
- `POST /pay` — create a Melio payment funded from the firm's operating
  account, stamped with `externalId = Clio matter ID`, with get-or-create
  vendor payee accounts keyed by `vendor:<slug>` externalIds.
- `POST /sync` — list recent Melio payments and write exactly one Clio
  Manage `ExpenseEntry` per completed, matter-mapped payment; idempotent
  across runs via the local payment → activity map.
- Clio OAuth 2.0 connect flow (`/connect/clio`, `/oauth/clio/callback`)
  and `GET /payments` local state view; `GET /health`.
- Melio Payouts API client with `api-key` / `Melio-Entity-Id` headers and
  the required `Idempotency-Key` on payment creation; sandbox is the
  default environment.
- Exact Decimal dollar ↔ cent conversion.
- Test suite (13 tests) running entirely against `httpx.MockTransport`
  and injected fake clients — no network, no credentials.
- README and DESIGN docs, including the operating-funds-only trust-safety
  rule and the open questions to verify in Melio's sandbox.

### Known limitations

- No real API calls have been made yet; payload shapes follow the
  published API resource models and await sandbox verification.
- Clio OAuth tokens are held in memory only (reconnect after restart).
- No service authentication — run on localhost / a private network only.
