"""Secret Santa: draw ONE circle of givers.

Pure function: no database, no I/O. `rng` is passed in, so tests get repeatable
results from a seed.

Rules (decided with George, see the brief):
- One big circle A -> B -> C -> ... -> A: nobody simply swaps gifts with one person
  (except when there are only two participants).
- Nobody gives to themselves; excluded pairs (e.g. couples) never give to each other,
  in either direction.
- After the draw, when someone leaves, the service draws a FRESH circle for everyone
  left (decided 2026-12-01). Small "repairs" were dropped: whoever's target changed
  could work out someone else's pair from what they knew before.
- Small groups (decided 2026-12-01): one circle is kept even when so few circles are
  possible that people can work out the whole circle from their own target (3 people
  always; 4 with a couple excluded). The draw happens, and `easy_to_guess` lets the
  service warn the host.
"""

import random
from collections.abc import Collection, Iterator
from itertools import permutations

Pairs = dict[str, str]  # giver -> receiver
Exclusions = Collection[frozenset[str]]  # unordered pairs that must not be matched

# Upper bound on search steps over all attempts: impossible inputs fail fast instead
# of hanging. Split across ATTEMPTS fresh random starts.
SEARCH_BUDGET = 200_000
ATTEMPTS = 5


class NoValidAssignment(Exception):
    """No circle satisfies the rules. The message is safe to show to anyone."""


def _allowed(giver: str, receiver: str, exclusions: Exclusions) -> bool:
    return giver != receiver and frozenset({giver, receiver}) not in exclusions


_IMPOSSIBLE = "impossible"  # the whole search space was explored: no circle exists
_OUT_OF_STEPS = "out_of_steps"  # gave up this attempt; a circle may still exist


def _search(
    people: list[str],
    allowed: dict[str, list[str]],
    exclusions: Exclusions,
    rng: random.Random,
    budget: int,
) -> list[str] | str:
    """One attempt: depth-first search for a cycle through everyone ("Hamiltonian
    cycle"), with a LOOP and an explicit stack instead of recursion - so a big event
    can't hit Python's recursion limit.

    Invariant: options[i] holds the not-yet-tried candidates to follow path[i].
    Returns the circle as a path, or _IMPOSSIBLE / _OUT_OF_STEPS.
    """
    n = len(people)
    start = rng.choice(people)  # every circle passes through `start`, so this is exhaustive

    def shuffled_options(person: str) -> Iterator[str]:
        options = [q for q in allowed[person] if q not in used]
        rng.shuffle(options)
        return iter(options)

    path = [start]
    used = {start}
    options = [shuffled_options(start)]
    steps = 0
    while options:
        steps += 1
        if steps > budget:
            return _OUT_OF_STEPS
        nxt = next(options[-1], None)
        if nxt is None:  # every option after path[-1] failed: step back
            options.pop()
            used.discard(path.pop())
            continue
        # (nxt can't be in `used`: options were listed when path[-1] was added, and
        #  anyone added after that has been stepped back out of the path by now.)
        if len(path) + 1 == n:  # nxt is the last person: does the circle close?
            if _allowed(nxt, start, exclusions):
                return [*path, nxt]
            continue
        path.append(nxt)
        used.add(nxt)
        options.append(shuffled_options(nxt))
    return _IMPOSSIBLE


def draw_circle(participants: Collection[str], exclusions: Exclusions, rng: random.Random) -> Pairs:
    """A random single circle over all participants that respects the exclusions.

    Quick checks first refuse obviously impossible inputs. Then up to ATTEMPTS
    searches from fresh random starts share SEARCH_BUDGET steps; typical party sizes
    finish instantly on the first try.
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

    for _ in range(ATTEMPTS):
        found = _search(people, allowed, exclusions, rng, max(1, SEARCH_BUDGET // ATTEMPTS))
        if found == _IMPOSSIBLE:
            raise NoValidAssignment("No circle is possible with these exclusions. Remove one.")
        if isinstance(found, list):
            return {found[i]: found[(i + 1) % n] for i in range(n)}
    raise NoValidAssignment(
        "Couldn't find a circle with these exclusions (tried several times). "
        "Try again, or remove an exclusion."
    )


# Groups up to this size are checked exactly by listing every circle (6! = 720 at most);
# bigger groups always have plenty of circles unless heavily excluded (not checked).
GUESS_CHECK_MAX = 7


def easy_to_guess(participants: Collection[str], exclusions: Exclusions) -> bool:
    """True if someone could work out ANOTHER person's pair from their own target.

    A giver who knows "I give to r" knows the circle is one of those containing that
    step. If every such circle also contains some other step (e.g. "r gives to x"),
    they've learned that pair. So: for each step, intersect the steps of all circles
    containing it; anything left besides the step itself is a leak.
    (Review 2026-12-01: the first version only caught "the whole circle is revealed".)

    Depends only on who takes part and the exclusions - never on an actual draw - so
    it's safe to tell everyone. Exact for groups up to GUESS_CHECK_MAX; bigger groups
    are not checked (False), even if heavily excluded.
    Examples: 3 people -> True; 4 people -> False; 4 with a couple excluded -> True.
    """
    people = sorted(participants)
    n = len(people)
    if n < 2 or n > GUESS_CHECK_MAX:
        return False
    start, rest = people[0], people[1:]
    shared: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for order in permutations(rest):  # every circle once (it always passes `start`)
        circle = [start, *order]
        steps = {(circle[i], circle[(i + 1) % n]) for i in range(n)}
        if not all(_allowed(g, r, exclusions) for g, r in steps):
            continue
        for step in steps:
            shared[step] = shared[step] & steps if step in shared else set(steps)
    return any(len(common) > 1 for common in shared.values())
