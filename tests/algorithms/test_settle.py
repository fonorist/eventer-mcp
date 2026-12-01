"""Settle-up algorithm: balances -> transfers. Never-cut tests (PLAN 4.1)."""

from collections import defaultdict

import pytest
from hypothesis import given
from hypothesis import strategies as st

from eventer_mcp.algorithms.settle import Transfer, net_balances, settle
from eventer_mcp.algorithms.split import split_by_weights


def after(balances: dict[str, int], transfers: list[Transfer]) -> dict[str, int]:
    """Balances once the transfers are made."""
    result = defaultdict(int, balances)
    for t in transfers:
        result[t.payer] += t.amount_minor
        result[t.payee] -= t.amount_minor

    return dict(result)


# --- net_balances -----------------------------------------------------------------


def test_one_expense_shared_by_three() -> None:
    # Arrange - Anna paid ₪300 for dinner, shared equally by Anna, Ben and Chen
    shares = split_by_weights(30000, [1, 1, 1])

    # Act
    balances = net_balances(
        paid=[("anna", 30000)], owed=list(zip(["anna", "ben", "chen"], shares, strict=True))
    )

    # Assert - Anna is owed her ₪200 above her own share
    assert balances == {"anna": 20000, "ben": -10000, "chen": -10000}


def test_payments_reduce_what_is_owed() -> None:
    # Arrange - as above, then Ben already paid Anna back ₪100
    owed = [("anna", 10000), ("ben", 10000), ("chen", 10000)]

    # Act
    balances = net_balances(paid=[("anna", 30000)], owed=owed, payments=[("ben", "anna", 10000)])

    # Assert - Ben is even, so he's not listed
    assert balances == {"anna": 10000, "chen": -10000}


def test_nothing_happened_means_no_balances() -> None:
    # Act + Assert
    assert net_balances(paid=[], owed=[]) == {}


# --- settle -----------------------------------------------------------------------


def test_two_people_pay_the_one_who_paid() -> None:
    # Act
    transfers = settle({"anna": 20000, "ben": -10000, "chen": -10000})

    # Assert
    assert transfers == [Transfer("ben", "anna", 10000), Transfer("chen", "anna", 10000)]


def test_largest_debtor_pays_largest_creditor_first() -> None:
    # Arrange - Dana owes the most, Anna is owed the most
    balances = {"anna": 7000, "ben": 3000, "chen": -2000, "dana": -8000}

    # Act
    transfers = settle(balances)

    # Assert - 3 transfers for 4 people (n - 1), and everyone ends at 0
    assert transfers == [
        Transfer("dana", "anna", 7000),
        Transfer("chen", "ben", 2000),
        Transfer("dana", "ben", 1000),
    ]


def test_ties_are_broken_by_user_id() -> None:
    # Act
    transfers = settle({"bob": 500, "amy": 500, "zed": -500, "cat": -500})

    # Assert - same balances always give the same plan
    assert transfers == [Transfer("cat", "amy", 500), Transfer("zed", "bob", 500)]


def test_everyone_even_means_no_transfers() -> None:
    # Act + Assert
    assert settle({"anna": 0, "ben": 0}) == []


def test_balances_that_do_not_add_up_are_refused() -> None:
    # Act + Assert
    with pytest.raises(ValueError, match="add up to 0"):
        settle({"anna": 100, "ben": -50})


# --- properties (hypothesis) ---------------------------------------------------------

USERS = [f"u{i}" for i in range(8)]


@st.composite
def balanced(draw: st.DrawFn) -> dict[str, int]:
    """Random balances for 1-8 people that add up to 0 (last person takes the rest)."""
    people = draw(st.lists(st.sampled_from(USERS), min_size=1, max_size=8, unique=True))
    amounts = [draw(st.integers(-1_000_000, 1_000_000)) for _ in people[:-1]]
    amounts.append(-sum(amounts))
    return dict(zip(people, amounts, strict=True))


@given(balanced())
def test_settle_always_brings_everyone_to_zero(balances: dict[str, int]) -> None:
    # Act
    transfers = settle(balances)

    # Assert - even, few transfers, sensible transfers, nobody both pays and receives
    with_balance = sum(1 for amount in balances.values() if amount != 0)
    payers = {t.payer for t in transfers}
    payees = {t.payee for t in transfers}
    assert all(amount == 0 for amount in after(balances, transfers).values())
    assert len(transfers) <= max(with_balance - 1, 0)
    assert all(t.amount_minor > 0 and t.payer != t.payee for t in transfers)
    assert payers.isdisjoint(payees)


@given(balanced())
def test_settle_does_not_depend_on_input_order(balances: dict[str, int]) -> None:
    # Arrange
    reversed_order = dict(reversed(list(balances.items())))

    # Act + Assert
    assert settle(balances) == settle(reversed_order)


@given(
    expenses=st.lists(
        st.tuples(
            st.sampled_from(USERS),  # who paid
            st.integers(1, 1_000_000),  # how much
            st.lists(st.sampled_from(USERS), min_size=1, unique=True),  # shared by
        ),
        max_size=10,
    ),
)
def test_expenses_split_then_settled_end_even(expenses: list[tuple[str, int, list[str]]]) -> None:
    """The whole M4 pipeline in miniature: split each expense exactly, net it, settle it."""
    # Arrange
    paid = [(payer, amount) for payer, amount, _ in expenses]
    owed = [
        (user, share)
        for _, amount, sharers in expenses
        for user, share in zip(sharers, split_by_weights(amount, [1] * len(sharers)), strict=True)
    ]

    # Act
    balances = net_balances(paid, owed)
    transfers = settle(balances)

    # Assert - balances add up to 0 and the transfers clear them all
    assert sum(balances.values()) == 0
    assert all(amount == 0 for amount in after(balances, transfers).values())
