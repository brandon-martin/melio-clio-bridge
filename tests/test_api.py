"""End-to-end bridge flows with fake Melio/Clio clients (no network).

Covers the two guarantees the bridge exists for:

1. /pay creates a Melio payment stamped with the Clio matter ID as its
   externalId, for the right amount of cents.
2. /sync writes exactly one Clio ExpenseEntry per completed payment --
   and a second /sync run writes none (idempotency).
"""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.store import Store

SETTINGS = Settings(
    clio_client_id="test-client-id",
    clio_client_secret="test-secret",
    melio_api_key="test-api-key",
    melio_funding_account_id="acct_operating",
    melio_env="sandbox",
)


class FakeMelio:
    """Stateful in-memory stand-in for MelioClient."""

    def __init__(self) -> None:
        self.payments: list[dict] = []
        self.created_payment_calls: list[dict] = []
        self._seq = 0

    def get_or_create_external_account(self, vendor_name: str) -> dict:
        return {"id": f"acct_vendor_{vendor_name}", "name": vendor_name}

    def create_payment(self, **kwargs) -> dict:
        self._seq += 1
        self.created_payment_calls.append(kwargs)
        payment = {
            "id": f"pay_{self._seq}",
            "status": "scheduled",
            "amount": kwargs["amount_cents"],
            "externalId": kwargs["matter_id"],
            "createdAt": "2026-12-21T17:00:00Z",
        }
        self.payments.append(payment)
        return payment

    def list_payments(self, *, limit: int = 50) -> list[dict]:
        return list(reversed(self.payments))[:limit]  # newest first

    def get_payment(self, payment_id: str) -> dict:
        return next(p for p in self.payments if p["id"] == payment_id)


class FakeClio:
    connected = True

    def __init__(self) -> None:
        self.expense_calls: list[dict] = []
        self._seq = 9000

    def authorize_url(self, *, state: str | None = None) -> str:
        return "https://app.clio.com/oauth/authorize?fake=1"

    def exchange_code(self, code: str) -> dict:
        return {"access_token": "fake-token"}

    def create_expense_entry(self, **kwargs) -> dict:
        self._seq += 1
        self.expense_calls.append(kwargs)
        return {"id": self._seq, **kwargs}


@pytest.fixture()
def env(tmp_path):
    melio = FakeMelio()
    clio = FakeClio()
    store = Store(tmp_path / "test.db")
    app = create_app(SETTINGS, melio=melio, clio=clio, store=store)
    with TestClient(app) as client:
        yield client, melio, clio, store
    store.close()


def test_health(env):
    client, *_ = env
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["melio_env"] == "sandbox"


def test_pay_stamps_payment_with_matter_external_id(env):
    client, melio, clio, store = env
    resp = client.post(
        "/pay",
        json={
            "matter_id": 12345,
            "vendor_name": "Acme Court Reporters",
            "amount": 19.99,
            "memo": "Referee fee",
            "billable": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["amount_cents"] == 1999  # dollars -> cents, exactly
    assert body["matter_id"] == 12345

    (call,) = melio.created_payment_calls
    assert call["matter_id"] == "12345"  # becomes the payment's externalId
    assert call["amount_cents"] == 1999
    assert call["originating_account_id"] == "acct_operating"

    (row,) = client.get("/payments").json()
    assert row["melio_payment_id"] == body["payment_id"]
    assert row["matter_id"] == "12345"
    assert row["clio_activity_id"] is None  # nothing expensed yet


def test_sync_expenses_completed_payment_exactly_once(env):
    client, melio, clio, store = env
    client.post(
        "/pay",
        json={
            "matter_id": 777,
            "vendor_name": "Kern Probate Referee",
            "amount": 250.00,
            "billable": False,  # firm absorbs it -> non-billable in Clio
        },
    )
    # Payment clears on Melio's side.
    melio.payments[0]["status"] = "completed"

    first = client.post("/sync", json={}).json()
    assert first["expenses_created"] == 1
    (call,) = clio.expense_calls
    assert call["matter_id"] == "777"
    assert call["amount_dollars"] == 250.00
    assert call["non_billable"] is True
    assert "pay_1" in call["note"]

    # Idempotency: re-running sync must not double-post the expense.
    second = client.post("/sync", json={}).json()
    assert second["expenses_created"] == 0
    assert len(clio.expense_calls) == 1

    (row,) = client.get("/payments").json()
    assert row["clio_activity_id"] is not None


def test_sync_skips_pending_and_unmapped_payments(env):
    client, melio, clio, store = env
    melio.payments.extend(
        [
            {  # still in flight -> not expensed
                "id": "pay_pending",
                "status": "scheduled",
                "amount": 5000,
                "externalId": "12345",
                "createdAt": "2026-12-21T17:00:00Z",
            },
            {  # completed but no matter stamp -> cannot expense to a matter
                "id": "pay_unmapped",
                "status": "completed",
                "amount": 7000,
                "createdAt": "2026-12-21T17:00:00Z",
            },
            {  # the only one that should post
                "id": "pay_done",
                "status": "completed",
                "amount": 10000,
                "externalId": "12345",
                "createdAt": "2026-12-21T17:00:00Z",
            },
        ]
    )
    result = client.post("/sync", json={}).json()
    assert result["checked"] == 3
    assert result["expenses_created"] == 1
    (call,) = clio.expense_calls
    assert call["amount_dollars"] == 100.00
    assert call["non_billable"] is False  # default: billable hard cost
