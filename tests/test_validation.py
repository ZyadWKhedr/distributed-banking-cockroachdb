from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas import AccountOpening, TransferOrder
from app.transfers import order_fingerprint


def test_transfer_order_rejects_self_transfer() -> None:
    lone_account = uuid4()
    with pytest.raises(ValidationError):
        TransferOrder(from_account_id=lone_account, to_account_id=lone_account, amount=Decimal("5"))


@pytest.mark.parametrize("bad_amount", ["0", "-1", "0.001", "12345678901234567.00"])
def test_transfer_order_rejects_bad_amounts(bad_amount: str) -> None:
    with pytest.raises(ValidationError):
        TransferOrder(from_account_id=uuid4(), to_account_id=uuid4(), amount=Decimal(bad_amount))


@pytest.mark.parametrize("bad_currency", ["usd", "US", "USDT", "12A"])
def test_transfer_order_rejects_bad_currency(bad_currency: str) -> None:
    with pytest.raises(ValidationError):
        TransferOrder(
            from_account_id=uuid4(), to_account_id=uuid4(), amount=Decimal("1"), currency=bad_currency
        )


def test_transfer_order_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        TransferOrder.model_validate(
            {"from_account_id": str(uuid4()), "to_account_id": str(uuid4()), "amount": "1", "memo": "x"}
        )


def test_account_opening_trims_name_and_defaults() -> None:
    opening = AccountOpening(owner_name="  Mona  ")
    assert opening.owner_name == "Mona"
    assert opening.currency == "USD"
    assert opening.opening_balance == Decimal("0.00")


def test_account_opening_rejects_negative_balance_and_blank_name() -> None:
    with pytest.raises(ValidationError):
        AccountOpening(owner_name="Mona", opening_balance=Decimal("-1"))
    with pytest.raises(ValidationError):
        AccountOpening(owner_name="   ")


def test_fingerprint_is_stable_across_equivalent_amounts() -> None:
    payer, payee = uuid4(), uuid4()
    plain = TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("10"))
    padded = TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("10.00"))
    assert order_fingerprint(plain) == order_fingerprint(padded)
    assert len(order_fingerprint(plain)) == 64


def test_fingerprint_changes_when_any_field_changes() -> None:
    payer, payee = uuid4(), uuid4()
    baseline = TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("10"))
    variants = [
        TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("10.01")),
        TransferOrder(from_account_id=payee, to_account_id=payer, amount=Decimal("10")),
        TransferOrder(from_account_id=payer, to_account_id=payee, amount=Decimal("10"), currency="EUR"),
    ]
    fingerprints = {order_fingerprint(variant) for variant in variants}
    assert order_fingerprint(baseline) not in fingerprints
    assert len(fingerprints) == 3
