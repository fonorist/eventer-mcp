"""Short, human-friendly IDs and invite codes.

IDs look like `evt_k3x9pa`: a type prefix (so the model and humans can tell an event
from an item at a glance) + 6 random characters. They're shown to the model, so they
must be short and contain no secrets.
"""

import secrets

# Lowercase letters + digits without look-alikes (no l/1, no o/0): 32 characters.
ID_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
# Uppercase for invite codes people type or read aloud (no O/0, no I/1): 32 characters.
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

# Prefixes per table, so every ID says what it is.
USER = "usr"
EVENT = "evt"
ITEM = "itm"
EXPENSE = "exp"
PAYMENT = "pay"


def new_id(prefix: str, length: int = 6) -> str:
    """Random ID like `evt_k3x9pa`. 32**6 = ~1 billion values per prefix.

    `secrets` (not `random`) = unpredictable, so IDs can't be guessed in sequence.
    The DB primary key still guarantees uniqueness.
    """
    return f"{prefix}_{''.join(secrets.choice(ID_ALPHABET) for _ in range(length))}"


def new_invite_code(length: int = 8) -> str:
    """Random invite code like `X7K2P9AB`.

    8 characters = 32**8 = ~10**12 codes: guessing a live code by trying codes over
    the network is impractical (6 characters, ~10**9, was too easy to brute-force).
    """
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(length))


def normalize_invite_code(code: str) -> str:
    """Accept what people actually type: ' x7k2-p9ab ' -> 'X7K2P9AB'."""
    return code.strip().upper().replace("-", "").replace(" ", "")
