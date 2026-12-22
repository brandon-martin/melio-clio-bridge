"""Melio <-> Clio bridge -- HTTP service.

Flows (see DESIGN.md for the full picture):

- Pay-from-Clio:  POST /pay creates a Melio payment (funded from the firm's
  OPERATING account, never trust) stamped with the Clio matter ID, and
  records pending state locally.
- Sync:           POST /sync lists recent Melio payments; each completed
  payment that maps to a matter and has no Clio expense yet gets exactly
  one ExpenseEntry in Clio Manage. Clio Accounting picks the entry up
  natively from Manage.

Run locally with:  uvicorn app.main:app --reload
"""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from .clio_client import ClioClient, ClioError, ClioNotConnected
from .config import Settings
from .melio_client import MelioClient, MelioError, is_completed, vendor_key
from .money import cents_to_dollars, dollars_to_cents
from .store import Store


class PayRequest(BaseModel):
    matter_id: int = Field(..., description="Clio Manage matter ID")
    vendor_name: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0, description="Dollar amount, e.g. 250.00")
    memo: str | None = None
    billable: bool = Field(
        True,
        description="True: the expense is a billable hard cost on the matter. "
        "False: recorded non-billable (the firm absorbs it).",
    )
    funding_account_id: str | None = Field(
        None,
        description="Melio internal account (acct_...) to pay from. Defaults "
        "to MELIO_FUNDING_ACCOUNT_ID. Must be an OPERATING account.",
    )


class SyncRequest(BaseModel):
    limit: int = Field(50, ge=1, le=200)


def _payment_date(payment: dict[str, Any]) -> str:
    """Best-effort ISO date for the Clio expense entry."""
    created = payment.get("createdAt") or payment.get("created_at") or ""
    if isinstance(created, str) and len(created) >= 10:
        return created[:10]
    return date.today().isoformat()


def create_app(
    settings: Settings | None = None,
    *,
    melio: MelioClient | Any | None = None,
    clio: ClioClient | Any | None = None,
    store: Store | None = None,
) -> FastAPI:
    """App factory. Clients/store are injectable so tests can substitute
    fakes without any network access."""
    settings = settings or Settings.from_env()
    store = store or Store(settings.database_path)
    melio = melio or MelioClient(settings)
    clio = clio or ClioClient(settings)

    app = FastAPI(
        title="Melio <-> Clio Bridge",
        summary="Pay vendor invoices through Melio; expense them onto Clio matters automatically.",
        version="0.1.0",
    )
    app.state.settings = settings
    app.state.store = store
    app.state.melio = melio
    app.state.clio = clio

    # -- health / connection --------------------------------------------

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "melio_env": settings.melio_env,
            "clio_connected": bool(getattr(clio, "connected", False)),
        }

    @app.get("/connect/clio")
    def connect_clio() -> RedirectResponse:
        if not settings.clio_client_id:
            raise HTTPException(
                500, "CLIO_CLIENT_ID is not configured; see .env.example"
            )
        return RedirectResponse(clio.authorize_url())

    @app.get("/oauth/clio/callback")
    def clio_callback(code: str = Query(...)) -> dict[str, Any]:
        try:
            clio.exchange_code(code)
        except ClioError as exc:
            raise HTTPException(502, f"Clio token exchange failed: {exc}") from exc
        return {"connected": True}

    # -- flow 1: pay from Clio -------------------------------------------

    @app.post("/pay")
    def pay(req: PayRequest) -> dict[str, Any]:
        funding = req.funding_account_id or settings.melio_funding_account_id
        if not funding:
            raise HTTPException(
                400,
                "No funding account: pass funding_account_id or set "
                "MELIO_FUNDING_ACCOUNT_ID (an OPERATING account id).",
            )
        amount_cents = dollars_to_cents(req.amount)
        try:
            account = melio.get_or_create_external_account(req.vendor_name)
            payment = melio.create_payment(
                originating_account_id=funding,
                receiving_account_id=account["id"],
                amount_cents=amount_cents,
                matter_id=str(req.matter_id),
                memo=req.memo,
            )
        except MelioError as exc:
            raise HTTPException(
                502, f"Melio payment failed ({exc.status_code}): {exc.body}"
            ) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Melio unreachable: {exc}") from exc

        store.save_vendor_account(
            vendor_key(req.vendor_name), req.vendor_name, account["id"]
        )
        row = store.upsert_payment(
            payment["id"],
            amount_cents=amount_cents,
            status=payment.get("status"),
            matter_id=str(req.matter_id),
            vendor_name=req.vendor_name,
            memo=req.memo,
            billable=req.billable,
        )
        return {
            "payment_id": payment["id"],
            "status": payment.get("status"),
            "matter_id": req.matter_id,
            "vendor_name": req.vendor_name,
            "vendor_account_id": account["id"],
            "amount_cents": amount_cents,
            "recorded": row["clio_activity_id"] is not None,
        }

    # -- flow 2: sync payments -> Clio expenses ---------------------------

    @app.post("/sync")
    def sync(req: SyncRequest | None = None) -> dict[str, Any]:
        limit = (req or SyncRequest()).limit
        try:
            payments = melio.list_payments(limit=limit)
        except MelioError as exc:
            raise HTTPException(
                502, f"Melio list payments failed ({exc.status_code}): {exc.body}"
            ) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Melio unreachable: {exc}") from exc

        created = 0
        skipped = 0
        for payment in payments:
            payment_id = payment.get("id")
            if not payment_id:
                continue
            matter_id = payment.get("externalId")
            row = store.upsert_payment(
                payment_id,
                amount_cents=int(payment.get("amount", 0)),
                status=payment.get("status"),
                matter_id=str(matter_id) if matter_id else None,
            )
            # Idempotency gate: an expense is written only when the payment
            # is complete, maps to a matter, and has no activity recorded.
            if (
                not is_completed(payment.get("status"))
                or not row["matter_id"]
                or row["clio_activity_id"] is not None
            ):
                skipped += 1
                continue
            note_parts = [
                f"{row['vendor_name'] or 'Vendor'} — paid via Melio",
                f"Melio payment {payment_id}",
            ]
            if row["memo"]:
                note_parts.append(row["memo"])
            try:
                activity = clio.create_expense_entry(
                    matter_id=row["matter_id"],
                    date=_payment_date(payment),
                    amount_dollars=cents_to_dollars(row["amount_cents"]),
                    note="; ".join(note_parts),
                    non_billable=not bool(row["billable"]),
                )
            except ClioNotConnected as exc:
                raise HTTPException(409, str(exc)) from exc
            except ClioError as exc:
                raise HTTPException(
                    502,
                    f"Clio expense failed for payment {payment_id} "
                    f"({exc.status_code}): {exc.body}",
                ) from exc
            store.mark_activity(payment_id, int(activity["id"]))
            created += 1
        return {"checked": len(payments), "expenses_created": created, "skipped": skipped}

    # -- local state -------------------------------------------------------

    @app.get("/payments")
    def payments() -> list[dict[str, Any]]:
        rows = store.list_payments()
        for row in rows:
            row["billable"] = bool(row["billable"])
        return rows

    return app


app = create_app()
