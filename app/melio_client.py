"""Client for the Melio Payouts API (https://developers.melio.com).

Key facts about the API this client is built against:

- Base URLs: sandbox https://api.staging01.melio.com/v2,
  production https://api.melio.com/v2 (selected via Settings.melio_env).
- Auth is an `api-key` header; most calls also need a `Melio-Entity-Id`
  header (an `ent_...` id, or the sentinel `me`).
- Amounts are integer cents.
- Resources accept an `externalId`, unique per partner per resource type.
  The bridge stamps every Payment with externalId = the Clio matter ID, so
  any payment can be traced back to its matter from either side.
- POST /payments REQUIRES an `Idempotency-Key` header; the bridge derives
  a fresh key per intended payment so retries never double-pay.

Payload shapes follow the documented resource model (Entity / Account /
Payment). They should be re-verified against the sandbox before any
production use -- see DESIGN.md, "Open questions".
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import httpx

from .config import Settings

# Payment statuses treated as "money has moved; safe to expense in Clio".
# Melio's lifecycle vocabulary should be confirmed in the sandbox; keeping
# the set in one place makes that a one-line change.
COMPLETED_STATUSES = frozenset({"completed", "processed", "paid", "delivered"})


def is_completed(status: str | None) -> bool:
    return bool(status) and status.lower() in COMPLETED_STATUSES


def vendor_key(name: str) -> str:
    """Stable externalId for a vendor's external account, e.g. 'vendor:acme-court-reporters'."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return f"vendor:{slug}"


class MelioError(RuntimeError):
    def __init__(self, status_code: int, body: Any) -> None:
        super().__init__(f"Melio API error {status_code}: {body!r}")
        self.status_code = status_code
        self.body = body


class MelioClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._settings = settings
        self._http = httpx.Client(
            base_url=settings.melio_base_url,
            transport=transport,
            timeout=timeout,
        )

    # -- plumbing --------------------------------------------------------

    def _headers(self, *, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "api-key": self._settings.melio_api_key,
            "Melio-Entity-Id": self._settings.melio_entity_id,
            "Content-Type": "application/json",
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._http.request(method, path, **kwargs)
        if response.status_code >= 400:
            try:
                body: Any = response.json()
            except ValueError:
                body = response.text
            raise MelioError(response.status_code, body)
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    # -- accounts --------------------------------------------------------

    def find_external_account(self, external_id: str) -> dict[str, Any] | None:
        """Look an account up by its externalId; None if it does not exist yet."""
        data = self._request(
            "GET", "/accounts", params={"externalId": external_id},
            headers=self._headers(),
        )
        items = data if isinstance(data, list) else data.get("data", [])
        return items[0] if items else None

    def create_external_account(
        self, vendor_name: str, *, external_id: str | None = None
    ) -> dict[str, Any]:
        """Create a payee (external) account for a vendor, payable by check.

        Check delivery needs the vendor's mailing address; Melio collects /
        confirms payee details during its own onboarding flow. The bridge
        creates the account shell keyed by externalId so repeat payments to
        the same vendor reuse it.
        """
        payload = {
            "type": "external",
            "name": vendor_name,
            "externalId": external_id or vendor_key(vendor_name),
            "deliveryPreference": "check",
        }
        return self._request(
            "POST", "/accounts", json=payload, headers=self._headers()
        )

    def get_or_create_external_account(self, vendor_name: str) -> dict[str, Any]:
        key = vendor_key(vendor_name)
        existing = self.find_external_account(key)
        if existing is not None:
            return existing
        return self.create_external_account(vendor_name, external_id=key)

    # -- payments --------------------------------------------------------

    def create_payment(
        self,
        *,
        originating_account_id: str,
        receiving_account_id: str,
        amount_cents: int,
        matter_id: str,
        memo: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Create a payment, stamped with externalId = the Clio matter ID.

        `idempotency_key` defaults to a fresh UUID; callers retrying a
        specific intended payment should pass the same key again so Melio
        replays the original response instead of paying twice.
        """
        payload: dict[str, Any] = {
            "originatingAccountId": originating_account_id,
            "receivingAccountId": receiving_account_id,
            "amount": amount_cents,
            "externalId": str(matter_id),
        }
        if memo:
            payload["noteToRecipient"] = memo
        return self._request(
            "POST",
            "/payments",
            json=payload,
            headers=self._headers(
                idempotency_key=idempotency_key or uuid.uuid4().hex
            ),
        )

    def get_payment(self, payment_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/payments/{payment_id}", headers=self._headers()
        )

    def list_payments(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Recent payments, newest first."""
        data = self._request(
            "GET", "/payments", params={"limit": limit}, headers=self._headers()
        )
        if isinstance(data, list):
            return data
        return data.get("data", [])
