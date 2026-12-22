"""Dollar <-> cent conversion must be exact: Melio takes integer cents,
Clio takes dollars, and a one-cent drift on a client cost is a real error."""

from app.money import cents_to_dollars, dollars_to_cents


def test_whole_dollars():
    assert dollars_to_cents(250) == 25000
    assert dollars_to_cents(250.0) == 25000


def test_fractional_dollars():
    assert dollars_to_cents(19.99) == 1999
    assert dollars_to_cents(0.01) == 1
    assert dollars_to_cents("1234.56") == 123456


def test_no_float_error():
    # 0.1 + 0.2 style inputs must not leak binary float error into cents.
    assert dollars_to_cents(0.1 + 0.2) == 30
    assert dollars_to_cents(2.675) == 268  # rounds half-up via Decimal(str(...))


def test_cents_back_to_dollars():
    assert cents_to_dollars(25000) == 250.00
    assert cents_to_dollars(1999) == 19.99
    assert cents_to_dollars(1) == 0.01
