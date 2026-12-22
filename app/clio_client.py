"""Client for the Clio Manage API v4 (https://app.clio.com/api/v4).

OAuth 2.0 authorization-code flow:

1. The firm admin visits GET /connect/clio in the bridge, which redirects
   to Clio's authorize URL built by `authorize_url()`.
2. Clio redirects back to the bridge's callback with a `code`.
3. `exchange_code()` trades the code for access/refresh tokens.

Tokens are held in memory on the client instance for this Phase 1 scaffold
(single-firm, single-process). Persisting/refreshing tokens across restarts
is a Phase 2 item -- see DESIGN.md.

The bridge writes only to Clio Manage. Clio Accounting consumes Manage
data (activities, bills, transactions) natively, so no separate Accounting
API is needed for expense entries to reach the firm's books.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import httpx

from .config import (
    CLIO_API_BASE,
    CLIO_OAUTH_AUTHORIZE_URL,
    CLIO_OAUTH_TOKEN_URL,
    Settings,
)


class ClioError(RuntimeError):
    def __init__(self, status_code: int, body: Any) -> None:
        super().__init__(f"Clio API error {status_code}: {body!r}")
        self.status_code = status_code
        self.body = body


class ClioNotConnected(RuntimeError):
    """Raised when an API call is attempted before OAuth has completed."""


class ClioClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._timeout = timeout
        self.access_token: str | None = None
        self.refresh_token: str | None = None

    # -- OAuth -----------------------------------------------------------

    def authorize_url(self, *, state: str | None = None) -> str:
        params = {
            "response_type": "code",
            "client_id": self._settings.clio_client_id,
            "redirect_uri": self._settings.clio_redirect_uri,
        }
        if state:
            params["state"] = state
        return f"{CLIO_OAUTH_AUTHORIZE_URL}?{urlencode(params)}"

    def exchange_code(self, code: str) -> dict[str, Any]:
        with httpx.Client(transport=self._transport, timeout=self._timeout) as http:
            response = http.post(
                CLIO_OAUTH_TOKEN_URL,
                data={
                    "client_id": self._settings.clio_client_id,
                    "client_secret": self._settings.clio_client_secret,
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self._settings.clio_redirect_uri,
                },
            )
        if response.status_code >= 400:
            raise ClioError(response.status_code, response.text)
        tokens = response.json()
        self.access_token = tokens["access_token"]
        self.refresh_token = tokens.get("refresh_token")
        return tokens

    @property
    def connected(self) -> bool:
        return self.access_token is not None

    # -- API -------------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        if not self.connected:
            raise ClioNotConnected(
                "Clio is not connected; complete OAuth via /connect/clio first."
            )
        headers = {"Authorization": f"Bearer {self.access_token}"}
        with httpx.Client(
            base_url=CLIO_API_BASE,
            transport=self._transport,
            timeout=self._timeout,
        ) as http:
            response = http.request(method, path, headers=headers, **kwargs)
        if response.status_code >= 400:
            try:
                body: Any = response.json()
            except ValueError:
                body = response.text
            raise ClioError(response.status_code, body)
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def get_matters(self, *, limit: int = 50) -> list[dict[str, Any]]:
        data = self._request(
            "GET",
            "/matters.json",
            params={"fields": "id,display_number,description,status", "limit": limit},
        )
        return data.get("data", [])

    def create_expense_entry(
        self,
        *,
        matter_id: int | str,
        date: str,
        amount_dollars: float,
        note: str,
        non_billable: bool = False,
        quantity: float = 1,
    ) -> dict[str, Any]:
        """Create a hard-cost ExpenseEntry activity on a matter.

        Returns the created activity (its `id` is what the bridge stores
        against the Melio payment for idempotency).
        """
        payload = {
            "data": {
                "type": "ExpenseEntry",
                "matter": {"id": int(matter_id)},
                "date": date,
                "price": amount_dollars,
                "quantity": quantity,
                "note": note,
                "non_billable": non_billable,
            }
        }
        data = self._request("POST", "/activities.json", json=payload)
        return data.get("data", data)
