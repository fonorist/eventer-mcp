"""Split an amount of money in proportion to weights - exactly, to the last agora.

Used for: the shopping list (an item's estimate split by quantity) and, in M4, sharing
expenses. One rule everywhere:

1. Each part gets the rounded-DOWN exact share: total * weight // sum(weights).
2. The few agorot left over are handed out one at a time, to the parts with the
   largest rounding loss first (ties: earlier part first).

So the shares always add up to exactly `total`, and no share is ever more than one
agora away from its exact proportion. ("Largest remainder" method.)
"""


def split_by_weights(total: int, weights: list[int]) -> list[int]:
    """split_by_weights(1000, [1, 1, 1]) -> [334, 333, 333]."""
    if total < 0:
        raise ValueError("total must not be negative")
    if not weights or any(w < 0 for w in weights) or sum(weights) == 0:
        raise ValueError("weights must be non-negative with a positive sum")
    weight_sum = sum(weights)
    shares = [total * w // weight_sum for w in weights]
    leftover = total - sum(shares)
    # Rounding loss of each part, as an exact integer (total*w mod weight_sum).
    by_loss = sorted(range(len(weights)), key=lambda i: (-(total * weights[i] % weight_sum), i))
    for i in by_loss[:leftover]:
        shares[i] += 1
    return shares
