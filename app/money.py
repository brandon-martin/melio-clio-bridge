"""Money conversions.

Melio's API speaks integer cents; Clio expense entries and this bridge's
HTTP API speak dollars. All conversions go through Decimal (built from the
string form of the input) so values like 19.99 never pick up binary float
error on the way to either API.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def dollars_to_cents(amount: float | int | str | Decimal) -> int:
    """Convert a dollar amount to integer cents, rounding half-up."""
    cents = (Decimal(str(amount)) * 100).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return int(cents)


def cents_to_dollars(cents: int) -> float:
    """Convert integer cents to a dollar float suitable for Clio's price field."""
    return float(Decimal(cents) / 100)
