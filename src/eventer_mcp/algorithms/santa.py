"""Secret Santa: draw ONE circle of givers, and repair it when people leave or join.

Pure functions: no database, no I/O. `rng` is passed in, so tests (and the service,
if it wants) get repeatable results from a seed.

Rules (decided with George, see the brief):
- One big circle A -> B -> C -> ... -> A: nobody simply swaps gifts with one person
  (except when there are only two participants).
- Nobody gives to themselves; excluded pairs (e.g. couples) never give to each other,
  in either direction.
- After the draw, changes REPAIR the circle so as few people as possible get a new
  target: leaving -> only the leaver's giver (else ~3 people); joining -> one giver.
"""

import random
from collections.abc import Collection, Mapping

Pairs = dict[str, str]  # giver -> receiver
Exclusions = Collection[frozenset[str]]  # unordered pairs that must not be matched

# Upper bound on search steps: impossible inputs fail fast instead of hanging.
SEARCH_BUDGET = 200_000


class NoValidAssignment(Exception):
    """No circle (or repair) satisfies the rules. The message is safe to show the host."""


def _allowed(giver: str, receiver: str, exclusions: Exclusions) -> bool:
    return giver != receiver and frozenset({giver, receiver}) not in exclusions


def draw_circle(participants: Collection[str], exclusions: Exclusions, rng: random.Random) -> Pairs:
    """A random single circle over all participants that respects the exclusions.

    Search: random-order depth-first search for a cycle through everyone (a
    "Hamiltonian cycle"). Quick checks first refuse obviously impossible inputs; the
    step budget stops pathological ones. Typical party sizes finish instantly.
    """
    people = list(participants)
    if len(set(people)) != len(people):
        raise ValueError("participants must be unique")
    n = len(people)
    if n < 2:
        raise NoValidAssignment("Secret Santa needs at least 2 participants.")

    allowed = {p: [q for q in people if _allowed(p, q, exclusions)] for p in people}
    needed = 1 if n == 2 else 2  # in a circle everyone has a giver AND a receiver
    if any(len(neighbours) < needed for neighbours in allowed.values()):
        raise NoValidAssignment(
            "Can't make the circle: someone has too many exclusions. Remove an exclusion."
        )

    order = people[:]
    rng.shuffle(order)
    start = order[0]
    path = [start]
    used = {start}
    steps = 0

    def extend() -> bool:
        nonlocal steps
        steps += 1
        if steps > SEARCH_BUDGET:
            raise NoValidAssignment("Couldn't find a circle with these exclusions. Remove one.")
        if len(path) == n:
            return _allowed(path[-1], start, exclusions)  # close the circle
        candidates = [q for q in allowed[path[-1]] if q not in used]
        rng.shuffle(candidates)
        for q in candidates:
            path.append(q)
            used.add(q)
            if extend():
                return True
            path.pop()
            used.discard(q)
        return False

    if not extend():
        raise NoValidAssignment("No circle is possible with these exclusions. Remove one.")
    return {path[i]: path[(i + 1) % n] for i in range(n)}


def remove_from_circle(
    pairs: Mapping[str, str], leaving: str, exclusions: Exclusions, rng: random.Random
) -> Pairs:
    """`leaving` drops out. Close the gap so as few targets as possible change.

    Before: G -> L -> R. Best case: G -> R (only G changes).
    If G -> R is excluded: move one other person Z next to the gap instead:
        ... A -> Z -> B ...   becomes   ... A -> B ... G -> Z -> R
    (A, G and Z change: 3 people). Otherwise NoValidAssignment: the host must redraw.
    """
    if leaving not in pairs:
        raise ValueError(f"{leaving} is not in the circle")
    giver = next(g for g, r in pairs.items() if r == leaving)
    receiver = pairs[leaving]
    remaining = {g: r for g, r in pairs.items() if g != leaving}
    if len(remaining) < 2:
        raise NoValidAssignment("Secret Santa needs at least 2 participants.")

    if _allowed(giver, receiver, exclusions):
        remaining[giver] = receiver
        return remaining

    # Walk the rest of the circle as a path: receiver -> ... -> giver.
    path = [receiver]
    while path[-1] != giver:
        path.append(remaining[path[-1]])
    movable = path[1:-1]  # anyone strictly inside the path
    rng.shuffle(movable)
    predecessor = {path[i + 1]: path[i] for i in range(len(path) - 1)}
    for z in movable:
        a, b = predecessor[z], remaining[z]
        if (
            _allowed(a, b, exclusions)
            and _allowed(giver, z, exclusions)
            and _allowed(z, receiver, exclusions)
        ):
            repaired = dict(remaining)
            repaired[a] = b
            repaired[giver] = z
            repaired[z] = receiver
            return repaired
    raise NoValidAssignment(
        "Can't close the circle without breaking an exclusion; the host needs to redraw."
    )


def insert_into_circle(
    pairs: Mapping[str, str], joining: str, exclusions: Exclusions, rng: random.Random
) -> Pairs:
    """`joining` enters the circle between some X -> Y: X -> joining -> Y.
    Only X's target changes. Tries the possible spots in random order."""
    if joining in pairs:
        raise ValueError(f"{joining} is already in the circle")
    spots = list(pairs.items())
    rng.shuffle(spots)
    for x, y in spots:
        if _allowed(x, joining, exclusions) and _allowed(joining, y, exclusions):
            extended = dict(pairs)
            extended[x] = joining
            extended[joining] = y
            return extended
    raise NoValidAssignment(
        "There's no place in the circle that respects the exclusions; the host needs to redraw."
    )
