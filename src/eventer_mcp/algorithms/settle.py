"""Settle-up: who pays whom so everyone ends even. Pure functions, no database.

Two steps:
1. `net_balances` - one number per person from everything that happened:
   + what they paid for the group, - their share of each expense,
   + payments they sent back, - payments they received.
   Positive = the group owes them; negative = they owe the group. Always sums to 0.
2. `settle` - turns balances into transfers: repeatedly the person who owes the most
   pays the person who is owed the most, as much as possible.

Why greedy: finding the truly smallest number of transfers is NP-hard (it means
finding the most subgroups whose balances cancel out exactly). The greedy rule is the
standard practical choice: every transfer settles at least one person fully, so there
are never more than (people with a balance - 1) transfers, and nobody both pays and
receives. Ties are broken by user id, so the same balances always give the same plan.
"""

import heapq
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Transfer:
    """`payer` sends `amount_minor` (agorot, always > 0) to `payee`."""

    payer: str
    payee: str
    amount_minor: int


def net_balances(
    paid: Iterable[tuple[str, int]],
    owed: Iterable[tuple[str, int]],
    payments: Iterable[tuple[str, str, int]] = (),
) -> dict[str, int]:
    """Net balance per person (only people with a non-zero balance are returned).

    paid:     (user, amount) - user paid this much for the group (one per expense)
    owed:     (user, share)  - user's share of an expense (shares of one expense add up
              to its amount - see algorithms/split.py)
    payments: (from_user, to_user, amount) - money already sent back between people
    """
    balance: defaultdict[str, int] = defaultdict(int)

    for user, amount in paid:
        balance[user] += amount
    for user, share in owed:
        balance[user] -= share
    for sender, receiver, amount in payments:
        balance[sender] += amount  # paying back reduces what you owe
        balance[receiver] -= amount  # being paid back reduces what you're owed
    return {user: amount for user, amount in balance.items() if amount != 0}


def settle(balances: Mapping[str, int]) -> list[Transfer]:
    """Transfers that bring every balance to 0 (see the module docstring).

    settle({"anna": 200, "ben": -100, "chen": -100})
      -> [Transfer("ben", "anna", 100), Transfer("chen", "anna", 100)]
    """
    if sum(balances.values()) != 0:
        raise ValueError("balances must add up to 0")

    # Max-heaps via negated amounts; the user id breaks ties (smaller id first).
    owes = [(amount, user) for user, amount in balances.items() if amount < 0]  # amount < 0
    owed = [(-amount, user) for user, amount in balances.items() if amount > 0]
    heapq.heapify(owes)
    heapq.heapify(owed)

    transfers: list[Transfer] = []
    while owes:
        debt, payer = heapq.heappop(owes)  # most negative = owes the most
        credit, payee = heapq.heappop(owed)  # most negative = is owed the most
        amount = min(-debt, -credit)
        transfers.append(Transfer(payer=payer, payee=payee, amount_minor=amount))
        if -debt > amount:  # payer still owes something
            heapq.heappush(owes, (debt + amount, payer))
        if -credit > amount:  # payee is still owed something
            heapq.heappush(owed, (credit + amount, payee))
    return transfers
