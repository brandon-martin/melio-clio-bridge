"""Melio Payouts API client, exercised against httpx.MockTransport.

Verifies the wire contract the bridge depends on: api-key and entity
headers on every call, the required Idempotency-Key on POST /payments, and
the externalId = Clio matter ID stamp on the payment body.
"""

import json

import httpx

from app.config import Settings
from app.melio_client import MelioClient

SETTINGS = Settings(
    melio_api_key="test-api-key",
    melio_entity_id="ent_test",
    melio_env="sandbox",
)


def make_client(handler) -> MelioClient:
    return MelioClient(SETTINGS, transport=httpx.MockTransport(handler))


def test_create_payment_sends_required_headers_and_matter_stamp():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        captured["body"] = json.loads(request.content)
        return httpx.Response(201, json={"id": "pay_123", "status": "scheduled"})

    client = make_client(handler)
    payment = client.create_payment(
        originating_account_id="acct_operating",
        receiving_account_id="acct_vendor",
        amount_cents=25000,
        matter_id="12345",
        memo="Probate referee fee",
        idempotency_key="fixed-key-for-test",
    )

    assert payment["id"] == "pay_123"
    headers = captured["headers"]
    assert headers["api-key"] == "test-api-key"
    assert headers["melio-entity-id"] == "ent_test"
    assert headers["idempotency-key"] == "fixed-key-for-test"
    body = captured["body"]
    assert body["amount"] == 25000  # integer cents, not dollars
    assert body["externalId"] == "12345"  # stamped with the Clio matter ID
    assert body["originatingAccountId"] == "acct_operating"
    assert body["receivingAccountId"] == "acct_vendor"


def test_create_payment_generates_idempotency_key_when_not_given():
    seen_keys = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_keys.append(request.headers.get("idempotency-key"))
        return httpx.Response(201, json={"id": "pay_x", "status": "scheduled"})

    client = make_client(handler)
    client.create_payment(
        originating_account_id="acct_op",
        receiving_account_id="acct_v",
        amount_cents=100,
        matter_id="1",
    )
    assert seen_keys[0]  # present and non-empty: POST /payments requires it


def test_get_or_create_external_account_reuses_existing():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "acct_existing", "name": "Acme"}]}
            )
        raise AssertionError("should not create an account that already exists")

    client = make_client(handler)
    account = client.get_or_create_external_account("Acme Court Reporters")
    assert account["id"] == "acct_existing"
    assert calls == [("GET", "/v2/accounts")]


def test_get_or_create_external_account_creates_with_vendor_external_id():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        bodies.append(json.loads(request.content))
        return httpx.Response(201, json={"id": "acct_new"})

    client = make_client(handler)
    account = client.get_or_create_external_account("Acme Court Reporters")
    assert account["id"] == "acct_new"
    assert bodies[0]["externalId"] == "vendor:acme-court-reporters"
    assert bodies[0]["deliveryPreference"] == "check"


def test_list_payments_unwraps_data_envelope():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/payments"
        return httpx.Response(
            200,
            json={"data": [{"id": "pay_2"}, {"id": "pay_1"}]},  # newest first
        )

    client = make_client(handler)
    payments = client.list_payments()
    assert [p["id"] for p in payments] == ["pay_2", "pay_1"]
