"""Environment-based configuration for the Melio <-> Clio bridge.

All secrets come from environment variables (or a local .env file loaded by
the deployment environment). Nothing secret is ever committed to the repo;
see .env.example for the full list.

Safety default: MELIO_ENV defaults to "sandbox". Production money movement
must be opted into explicitly with MELIO_ENV=production.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

MELIO_BASE_URLS = {
    "sandbox": "https://api.staging01.melio.com/v2",
    "production": "https://api.melio.com/v2",
}

CLIO_API_BASE = "https://app.clio.com/api/v4"
CLIO_OAUTH_AUTHORIZE_URL = "https://app.clio.com/oauth/authorize"
CLIO_OAUTH_TOKEN_URL = "https://app.clio.com/oauth/token"


@dataclass(frozen=True)
class Settings:
    # Clio OAuth developer application credentials.
    clio_client_id: str = ""
    clio_client_secret: str = ""
    clio_redirect_uri: str = "http://localhost:8000/oauth/clio/callback"

    # Melio Payouts API credentials.
    melio_api_key: str = ""
    melio_entity_id: str = "me"  # sentinel "me" = the partner's sole entity
    melio_env: str = "sandbox"
    # Default OPERATING account (acct_...) payments are made from. The bridge
    # only ever pays from operating funds -- never trust. See README/DESIGN.
    melio_funding_account_id: str = ""

    database_path: str = "bridge.db"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            clio_client_id=os.environ.get("CLIO_CLIENT_ID", ""),
            clio_client_secret=os.environ.get("CLIO_CLIENT_SECRET", ""),
            clio_redirect_uri=os.environ.get(
                "CLIO_REDIRECT_URI", "http://localhost:8000/oauth/clio/callback"
            ),
            melio_api_key=os.environ.get("MELIO_API_KEY", ""),
            melio_entity_id=os.environ.get("MELIO_ENTITY_ID", "me"),
            melio_env=os.environ.get("MELIO_ENV", "sandbox").lower(),
            melio_funding_account_id=os.environ.get("MELIO_FUNDING_ACCOUNT_ID", ""),
            database_path=os.environ.get("DATABASE_PATH", "bridge.db"),
        )

    @property
    def melio_base_url(self) -> str:
        try:
            return MELIO_BASE_URLS[self.melio_env]
        except KeyError:
            raise ValueError(
                f"MELIO_ENV must be one of {sorted(MELIO_BASE_URLS)}, "
                f"got {self.melio_env!r}"
            ) from None
